import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  buildBuiltinDispatchPresets,
  EMPTY_DISPATCH_PRESET_SETTINGS,
  orderDispatchPresets,
  type DispatchPreset,
  type DispatchPresetBadge,
  type DispatchPresetPermissionMode,
  type DispatchPresetSettings,
} from '../../../daemon/src/dispatch-presets';
import type { AgentInfo, Api, ModelOption, StewardTaskPermissionMode } from '../api';
import { createModelCatalogLoader, type ModelCatalogLoader } from '../handoff-models';
import { useMinWidth } from '../hooks';
import { t } from '../i18n';
import { EFFORT_LABELS } from '../permissions';
import { EffortSlider } from './EffortSlider';
import { effortsForModel, ModelPicker, PermissionPicker } from './Pickers';
import { AgentMark, IconCheck, IconChevron, IconClose, IconPlus, IconTrash } from './icons';

export type DispatchPresetSaveScope = 'once' | 'thread' | 'global';

export interface DispatchPresetSelection {
  presetId: string | null;
  agent: string;
  model: string | null;
  effort: string | null;
  permissionMode: StewardTaskPermissionMode;
  objective: string;
  scope: DispatchPresetSaveScope;
  autoDispatchWithPreset: boolean;
}

export interface DispatchPresetDialogProps {
  api: Api;
  threadId: string;
  agents: readonly AgentInfo[];
  modelsByAgent?: Record<string, ModelOption[]>;
  settings: DispatchPresetSettings;
  onSettingsChange: (next: DispatchPresetSettings) => void;
  initialObjective?: string;
  requireObjective?: boolean;
  busy?: boolean;
  error?: string | null;
  onConfirm: (selection: DispatchPresetSelection) => Promise<void> | void;
  onClose: () => void;
}

function permissionModeLabel(mode: StewardTaskPermissionMode): string {
  if (mode === 'read_only') return t('mainConv.dock.permReadOnly');
  if (mode === 'ask') return t('mainConv.dock.permAsk');
  if (mode === 'full_access') return t('mainConv.dock.permFullAccess');
  return t('mainConv.dock.permAutoEdit');
}

function badgeLabel(badge: DispatchPresetBadge): string {
  if (badge === 'thread') return t('dispatchPreset.badge.thread');
  if (badge === 'global') return t('dispatchPreset.badge.global');
  if (badge === 'custom') return t('dispatchPreset.badge.custom');
  return t('dispatchPreset.badge.builtin');
}

function isEditableElement(el: EventTarget | null): boolean {
  if (!(el instanceof HTMLElement)) return false;
  const tag = el.tagName;
  return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || el.isContentEditable;
}

const EMPTY_MODELS_BY_AGENT: Record<string, ModelOption[]> = {};

export function DispatchPresetDialog({
  api,
  threadId,
  agents,
  modelsByAgent: initialModelsByAgent = EMPTY_MODELS_BY_AGENT,
  settings: rawSettings,
  onSettingsChange,
  initialObjective = '',
  requireObjective = true,
  busy = false,
  error = null,
  onConfirm,
  onClose,
}: DispatchPresetDialogProps) {
  const desktop = useMinWidth(901);
  const settings = rawSettings ?? EMPTY_DISPATCH_PRESET_SETTINGS;

  const availableAgents = useMemo(
    () => agents.filter((a) => !a.hidden && a.available),
    [agents],
  );
  const availableAgentIds = useMemo(
    () => new Set(availableAgents.map((a) => a.id)),
    [availableAgents],
  );

  const [catalogByAgent, setCatalogByAgent] = useState<Record<string, ModelOption[]>>(initialModelsByAgent);
  const [catalogStatusByAgent, setCatalogStatusByAgent] = useState<Record<string, 'loading' | 'ready' | 'error'>>({});

  // Sync any newly arrived models from parent cache.
  useEffect(() => {
    if (initialModelsByAgent === EMPTY_MODELS_BY_AGENT) return;
    setCatalogByAgent((prev) => ({ ...initialModelsByAgent, ...prev }));
  }, [initialModelsByAgent]);

  // Fetch live model catalogs for available agents that have not been loaded yet (for dynamic built-in combos).
  useEffect(() => {
    let alive = true;
    for (const agent of availableAgents) {
      if (agent.capabilities.modelCatalog === false) continue;
      if (catalogByAgent[agent.id]?.length) continue;
      void api
        .models(agent.id)
        .then((list) => {
          if (!alive) return;
          setCatalogByAgent((prev) => ({ ...prev, [agent.id]: list }));
          setCatalogStatusByAgent((prev) => ({ ...prev, [agent.id]: 'ready' }));
        })
        .catch(() => {
          if (!alive) return;
          setCatalogStatusByAgent((prev) => ({ ...prev, [agent.id]: 'error' }));
        });
    }
    return () => {
      alive = false;
    };
  }, [api, availableAgents]); // eslint-disable-line react-hooks/exhaustive-deps

  const builtinPresets = useMemo(
    () =>
      buildBuiltinDispatchPresets(availableAgents, catalogByAgent, {
        primaryModelFallback: t('dispatchPreset.primaryModel'),
        effortLabel: (effort) => EFFORT_LABELS[effort] ?? effort,
      }),
    [availableAgents, catalogByAgent],
  );

  const threadDefaultPresetId = settings.threadDefaults[threadId] ?? null;
  const globalDefaultPresetId = settings.globalDefaultPresetId ?? null;

  const orderedPresets = useMemo(
    () =>
      orderDispatchPresets(settings.customPresets, builtinPresets, {
        threadDefaultPresetId,
        globalDefaultPresetId,
        availableAgentIds,
      }),
    [settings.customPresets, builtinPresets, threadDefaultPresetId, globalDefaultPresetId, availableAgentIds],
  );

  const [selectedPresetId, setSelectedPresetId] = useState<string | null>(
    () => orderedPresets[0]?.preset.id ?? null,
  );
  const [objective, setObjective] = useState(initialObjective);
  const [scope, setScope] = useState<DispatchPresetSaveScope>(() =>
    requireObjective ? 'once' : threadDefaultPresetId ? 'thread' : 'global',
  );
  const [autoDispatch, setAutoDispatch] = useState(
    () => Boolean(settings.autoDispatchWithPreset || (threadId && settings.autoDispatchByThread?.[threadId])),
  );
  const [customOpen, setCustomOpen] = useState(false);

  // Custom parameter editor state (reusing ModelCatalogLoader, ModelPicker, EffortSlider, PermissionPicker).
  const initialCustomAgent = orderedPresets[0]?.preset.agent ?? availableAgents[0]?.id ?? '';
  const [customAgent, setCustomAgent] = useState(initialCustomAgent);
  const [customModel, setCustomModel] = useState<string | null>(orderedPresets[0]?.preset.model ?? null);
  const [customEffort, setCustomEffort] = useState<string | null>(orderedPresets[0]?.preset.effort ?? null);
  const [customPerm, setCustomPerm] = useState<DispatchPresetPermissionMode>(
    orderedPresets[0]?.preset.permissionMode ?? 'auto_edit',
  );
  const [effortPreview, setEffortPreview] = useState<string | null | undefined>(undefined);
  const [presetName, setPresetName] = useState('');
  const [savingPreset, setSavingPreset] = useState(false);
  const [localError, setLocalError] = useState<string | null>(null);

  const loaderRef = useRef<ModelCatalogLoader | null>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  // Keep selected preset valid when list loads/changes.
  useEffect(() => {
    if (orderedPresets.length === 0) {
      setSelectedPresetId(null);
      return;
    }
    if (!selectedPresetId || !orderedPresets.some((item) => item.preset.id === selectedPresetId)) {
      setSelectedPresetId(orderedPresets[0]!.preset.id);
    }
  }, [orderedPresets, selectedPresetId]);

  useEffect(() => {
    if (!customAgent && availableAgents[0]?.id) {
      setCustomAgent(availableAgents[0].id);
    }
  }, [customAgent, availableAgents]);

  // Mount ModelCatalogLoader for the custom parameter editor.
  useEffect(() => {
    const loader = createModelCatalogLoader({
      initialAgent: customAgent,
      fetchModels: (agentId, refresh) => api.models(agentId, refresh),
      onCommit: (agentId, list) => {
        setCatalogByAgent((prev) => ({ ...prev, [agentId]: list }));
        setCatalogStatusByAgent((prev) => ({ ...prev, [agentId]: 'ready' }));
      },
    });
    loaderRef.current = loader;
    loader.mount();
    if (customAgent) {
      setCatalogStatusByAgent((prev) => (prev[customAgent] === 'ready' ? prev : { ...prev, [customAgent]: 'loading' }));
      void loader.load(customAgent, false);
    }
    return () => {
      loader.dispose();
      loaderRef.current = null;
    };
  }, [api]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    const loader = loaderRef.current;
    if (!loader || !customAgent) return;
    loader.setActiveAgent(customAgent);
    setCatalogStatusByAgent((prev) => (prev[customAgent] === 'ready' ? prev : { ...prev, [customAgent]: 'loading' }));
    void loader.load(customAgent, false);
  }, [customAgent]);

  const selectedEntry = useMemo(
    () => orderedPresets.find((entry) => entry.preset.id === selectedPresetId) ?? orderedPresets[0] ?? null,
    [orderedPresets, selectedPresetId],
  );

  const customAgentInfo = useMemo(
    () => availableAgents.find((a) => a.id === customAgent) ?? availableAgents[0] ?? null,
    [availableAgents, customAgent],
  );
  const customModels = customAgent ? (catalogByAgent[customAgent] ?? []) : [];
  const customEfforts = customAgentInfo
    ? effortsForModel(customModels, customModel, customAgentInfo.capabilities.effortLevels ?? [])
    : [];
  const customPermModes = customAgentInfo?.capabilities.permissionModes ?? [];

  const handleSaveCustomPreset = async () => {
    if (!customAgent || savingPreset) return;
    const agentLabel = customAgentInfo?.label ?? customAgent;
    const modelLabel = customModels.find((m) => m.id === customModel)?.label ?? customModel ?? '';
    const effortText = customEffort ? (EFFORT_LABELS[customEffort] ?? customEffort) : '';
    const fallbackName = [agentLabel, modelLabel, effortText].filter(Boolean).join(' · ') || agentLabel;
    const finalName = presetName.trim() || fallbackName;
    setSavingPreset(true);
    setLocalError(null);
    try {
      const updated = await api.patchDispatchPresets({
        upsertPreset: {
          name: finalName,
          agent: customAgent,
          model: customModel,
          effort: customEffort,
          permissionMode: customPerm,
        },
      });
      onSettingsChange(updated);
      const newest = updated.customPresets[updated.customPresets.length - 1];
      if (newest) setSelectedPresetId(newest.id);
      setPresetName('');
      setCustomOpen(false);
    } catch (err) {
      setLocalError(err instanceof Error ? err.message : String(err));
    } finally {
      setSavingPreset(false);
    }
  };

  const handleDeleteCustomPreset = async (presetId: string) => {
    setLocalError(null);
    try {
      const updated = await api.patchDispatchPresets({ deletePresetId: presetId });
      onSettingsChange(updated);
    } catch (err) {
      setLocalError(err instanceof Error ? err.message : String(err));
    }
  };

  const submitSelection = useCallback(async () => {
    if (busy || savingPreset) return;
    const trimmedObjective = objective.trim();
    if (requireObjective && !trimmedObjective) {
      setLocalError(t('dispatchPreset.objectiveRequired'));
      return;
    }

    const useCustom = customOpen && !selectedEntry;
    const activePreset: DispatchPreset | null = useCustom ? null : (selectedEntry?.preset ?? null);
    const chosenAgent = activePreset?.agent ?? customAgent;
    if (!chosenAgent) {
      setLocalError(t('dispatchPreset.noAgents'));
      return;
    }

    const chosenModel = activePreset ? activePreset.model : customModel;
    const chosenEffort = activePreset ? activePreset.effort : customEffort;
    const chosenPerm: StewardTaskPermissionMode = activePreset ? activePreset.permissionMode : customPerm;
    let effectivePresetId = activePreset?.id ?? null;

    setLocalError(null);

    // Persist thread/global default and auto-dispatch preference when requested.
    const prevAutoForScope =
      scope === 'thread'
        ? Boolean(threadId && settings.autoDispatchByThread?.[threadId])
        : settings.autoDispatchWithPreset;
    const needsPersist = scope !== 'once' || autoDispatch !== prevAutoForScope;
    if (needsPersist) {
      try {
        let currentSettings = settings;
        if (scope !== 'once' && !effectivePresetId) {
          const agentLabel = customAgentInfo?.label ?? chosenAgent;
          const autoName = [agentLabel, chosenModel, chosenEffort ? (EFFORT_LABELS[chosenEffort] ?? chosenEffort) : null]
            .filter(Boolean)
            .join(' · ');
          currentSettings = await api.patchDispatchPresets({
            upsertPreset: {
              name: autoName || agentLabel,
              agent: chosenAgent,
              model: chosenModel,
              effort: chosenEffort,
              permissionMode: chosenPerm,
            },
          });
          effectivePresetId = currentSettings.customPresets[currentSettings.customPresets.length - 1]?.id ?? null;
        }
        const patch = {
          ...(scope === 'thread' && effectivePresetId
            ? {
                threadDefault: { threadId, presetId: effectivePresetId },
                threadAutoDispatch: { threadId, enabled: autoDispatch },
              }
            : {}),
          ...(scope === 'global' && effectivePresetId
            ? {
                globalDefaultPresetId: effectivePresetId,
                autoDispatchWithPreset: autoDispatch,
              }
            : {}),
          ...(scope === 'once' ? { autoDispatchWithPreset: autoDispatch } : {}),
          ...(scope !== 'once' && activePreset?.builtin && effectivePresetId
            ? {
                builtinSnapshot: {
                  id: effectivePresetId,
                  agent: chosenAgent,
                  model: chosenModel,
                  effort: chosenEffort,
                  permissionMode: chosenPerm,
                },
              }
            : {}),
        };
        const saved = await api.patchDispatchPresets(patch);
        onSettingsChange(saved);
      } catch (err) {
        setLocalError(err instanceof Error ? err.message : String(err));
        return;
      }
    }

    await onConfirm({
      presetId: effectivePresetId,
      agent: chosenAgent,
      model: chosenModel,
      effort: chosenEffort,
      permissionMode: chosenPerm,
      objective: trimmedObjective,
      scope,
      autoDispatchWithPreset: autoDispatch,
    });
  }, [
    api,
    autoDispatch,
    busy,
    customAgent,
    customAgentInfo?.label,
    customEffort,
    customModel,
    customOpen,
    customPerm,
    objective,
    onConfirm,
    onSettingsChange,
    requireObjective,
    savingPreset,
    scope,
    selectedEntry,
    settings,
    threadId,
  ]);

  // Keyboard shortcuts: 1-9 to select preset, ArrowUp/Down to move, Enter to confirm, Escape to close.
  useEffect(() => {
    if (typeof window === 'undefined') return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.isComposing) return;
      if (document.querySelector('.pop-panel, [role=menu]')) return;
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        onCloseRef.current();
        return;
      }
      if (isEditableElement(e.target)) {
        if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) {
          e.preventDefault();
          void submitSelection();
        }
        return;
      }
      if (/^[1-9]$/.test(e.key) && !e.metaKey && !e.ctrlKey && !e.altKey) {
        const idx = Number(e.key) - 1;
        const target = orderedPresets[idx];
        if (target) {
          e.preventDefault();
          setSelectedPresetId(target.preset.id);
        }
        return;
      }
      if ((e.key === 'ArrowDown' || e.key === 'ArrowUp') && orderedPresets.length > 0) {
        e.preventDefault();
        const curIdx = Math.max(0, orderedPresets.findIndex((item) => item.preset.id === selectedPresetId));
        const nextIdx = e.key === 'ArrowDown'
          ? (curIdx + 1) % orderedPresets.length
          : (curIdx - 1 + orderedPresets.length) % orderedPresets.length;
        setSelectedPresetId(orderedPresets[nextIdx]!.preset.id);
        return;
      }
      if (e.key === 'Enter' && !e.shiftKey) {
        if (e.target instanceof HTMLButtonElement) return;
        e.preventDefault();
        void submitSelection();
      }
    };
    window.addEventListener('keydown', onKeyDown, true);
    return () => window.removeEventListener('keydown', onKeyDown, true);
  }, [orderedPresets, selectedPresetId, submitSelection]);

  const effectiveError = localError || error;
  const displayedEffort = effortPreview !== undefined ? effortPreview : customEffort;

  return (
    <div
      className={`dispatch-preset-scrim${desktop ? '' : ' is-sheet'}`}
      data-testid="dispatch-preset-scrim"
      onClick={() => {
        if (!busy) onClose();
      }}
    >
      <div
        className={`dispatch-preset-modal${desktop ? ' is-desktop' : ' is-sheet'}`}
        role="dialog"
        aria-modal="true"
        aria-labelledby="dispatch-preset-title"
        data-testid="dispatch-preset-dialog"
        onClick={(e) => e.stopPropagation()}
      >
        {!desktop && <div className="entity-drawer-handle" aria-hidden="true" />}
        <header className="dispatch-preset-head">
          <h2 id="dispatch-preset-title" className="dispatch-preset-title">
            {t('dispatchPreset.title')}
          </h2>
          <button
            type="button"
            className="icon-btn"
            data-testid="dispatch-preset-close"
            aria-label={t('common.close')}
            disabled={busy}
            onClick={onClose}
          >
            <IconClose size={15} />
          </button>
        </header>

        <div className="dispatch-preset-body">
          {requireObjective && (
            <label className="dispatch-preset-objective-field">
              <span className="dispatch-preset-label">{t('dispatchPreset.objectiveLabel')}</span>
              <textarea
                rows={2}
                className="dispatch-preset-textarea"
                data-testid="dispatch-preset-objective"
                placeholder={t('mainConv.dock.dispatchPlaceholder')}
                value={objective}
                disabled={busy}
                onChange={(e) => {
                  setObjective(e.target.value);
                  if (localError) setLocalError(null);
                }}
              />
            </label>
          )}

          {orderedPresets.length === 0 ? (
            <p className="dispatch-preset-empty">{t('dispatchPreset.noAgents')}</p>
          ) : (
            <div className="dispatch-preset-list" role="radiogroup" aria-label={t('dispatchPreset.title')}>
              {orderedPresets.map((entry, idx) => {
                const { preset, badges } = entry;
                const selected = preset.id === selectedEntry?.preset.id;
                const agentInfo = availableAgents.find((a) => a.id === preset.agent);
                const effortLabel = preset.effort ? (EFFORT_LABELS[preset.effort] ?? preset.effort) : null;
                const permLabel = permissionModeLabel(preset.permissionMode);
                const modelLabel =
                  (catalogByAgent[preset.agent] ?? []).find((m) => m.id === preset.model)?.label ??
                  preset.model ??
                  t('dispatchPreset.primaryModel');

                return (
                  <div
                    key={preset.id}
                    className={`dispatch-preset-row${selected ? ' is-selected' : ''}`}
                    data-testid="dispatch-preset-option"
                    data-preset-id={preset.id}
                    data-preset-rank={idx + 1}
                    data-preset-selected={selected ? 'true' : 'false'}
                  >
                    <button
                      type="button"
                      role="radio"
                      aria-checked={selected}
                      className="dispatch-preset-option-btn"
                      onClick={() => setSelectedPresetId(preset.id)}
                    >
                      <span className="dispatch-preset-num" aria-hidden="true">
                        {idx < 9 ? idx + 1 : '·'}
                      </span>
                      <span className="dispatch-preset-info">
                        <span className="dispatch-preset-row-top">
                          <span className="dispatch-preset-name">{preset.name}</span>
                          <span className="dispatch-preset-badges">
                            {badges.map((b) => (
                              <span key={b} className={`dispatch-preset-badge is-${b}`}>
                                {badgeLabel(b)}
                              </span>
                            ))}
                          </span>
                        </span>
                        <span className="dispatch-preset-sub">
                          <span className="dispatch-preset-agent">
                            {agentInfo?.icon && <AgentMark path={agentInfo.icon} size={11} />}
                            <span>{agentInfo?.label ?? preset.agent}</span>
                          </span>
                          <span aria-hidden="true">·</span>
                          <span>{modelLabel}</span>
                          {effortLabel && (
                            <>
                              <span aria-hidden="true">·</span>
                              <span>{effortLabel}</span>
                            </>
                          )}
                          <span aria-hidden="true">·</span>
                          <span>{permLabel}</span>
                        </span>
                      </span>
                      <span className="dispatch-preset-check" aria-hidden="true">
                        {selected && <IconCheck size={14} />}
                      </span>
                    </button>
                    {!preset.builtin && (
                      <button
                        type="button"
                        className="icon-btn dispatch-preset-del"
                        data-testid="dispatch-preset-delete"
                        aria-label={t('common.delete')}
                        title={t('common.delete')}
                        disabled={busy}
                        onClick={() => void handleDeleteCustomPreset(preset.id)}
                      >
                        <IconTrash size={13} />
                      </button>
                    )}
                  </div>
                );
              })}
            </div>
          )}

          {/* Collapsible custom parameter builder & save-as-new-preset */}
          <div className="dispatch-preset-custom">
            <button
              type="button"
              className="dispatch-preset-custom-toggle"
              data-testid="dispatch-preset-custom-toggle"
              aria-expanded={customOpen}
              onClick={() => setCustomOpen((v) => !v)}
            >
              <IconPlus size={12} />
              <span>{t('dispatchPreset.customSection')}</span>
              <span className={`dispatch-preset-custom-chev${customOpen ? ' open' : ''}`} aria-hidden="true">
                <IconChevron size={12} open />
              </span>
            </button>

            {customOpen && (
              <div className="dispatch-preset-custom-body" data-testid="dispatch-preset-custom-panel">
                <div className="dispatch-preset-custom-grid">
                  <div className="dispatch-preset-field">
                    <span className="dispatch-preset-field-label">{t('mainConv.dock.dispatchAgent')}</span>
                    <div className="dispatch-preset-agent-pills">
                      {availableAgents.map((agent) => (
                        <button
                          key={agent.id}
                          type="button"
                          className={`dispatch-preset-chip-btn${customAgent === agent.id ? ' is-active' : ''}`}
                          data-testid={`dispatch-custom-agent-${agent.id}`}
                          onClick={() => {
                            setCustomAgent(agent.id);
                            setCustomModel(null);
                            setCustomEffort(null);
                          }}
                        >
                          {agent.icon && <AgentMark path={agent.icon} size={12} />}
                          <span>{agent.label}</span>
                        </button>
                      ))}
                    </div>
                  </div>

                  {customAgentInfo && (
                    <div className="dispatch-preset-pickers-row">
                      <div className="dispatch-preset-field">
                        <span className="dispatch-preset-field-label">{t('entity.drawer.model')}</span>
                        <ModelPicker
                          catalog={customAgentInfo.capabilities.modelCatalog}
                          catalogStatus={catalogStatusByAgent[customAgent] ?? 'ready'}
                          onRetryCatalog={() => void loaderRef.current?.load(customAgent, true)}
                          models={customModels}
                          model={customModel}
                          efforts={customEfforts}
                          effort={customEffort}
                          onOpen={() => void loaderRef.current?.load(customAgent, true)}
                          onModel={(nextModel) => {
                            setCustomModel(nextModel);
                            const nextEfforts = effortsForModel(
                              customModels,
                              nextModel,
                              customAgentInfo.capabilities.effortLevels ?? [],
                            );
                            if (customEffort && !nextEfforts.includes(customEffort)) {
                              setCustomEffort(null);
                            }
                          }}
                          onEffort={(nextEffort) => setCustomEffort(nextEffort)}
                        />
                      </div>

                      <div className="dispatch-preset-field">
                        <span className="dispatch-preset-field-label">{t('entity.drawer.permission')}</span>
                        <div className="dispatch-preset-perm-wrap">
                          {customPermModes.length > 0 && customPerm !== 'read_only' && (
                            <PermissionPicker
                              modes={customPermModes}
                              value={customPerm}
                              canAsk={customAgentInfo.capabilities.approvals ?? true}
                              onChange={(mode) => setCustomPerm(mode as DispatchPresetPermissionMode)}
                            />
                          )}
                          <button
                            type="button"
                            className={`dispatch-preset-chip-btn${customPerm === 'read_only' ? ' is-active' : ''}`}
                            onClick={() =>
                              setCustomPerm((cur) => (cur === 'read_only' ? 'auto_edit' : 'read_only'))
                            }
                          >
                            {t('mainConv.dock.permReadOnly')}
                          </button>
                        </div>
                      </div>
                    </div>
                  )}

                  {customEfforts.length > 0 && (
                    <div className="dispatch-preset-field">
                      <span className="dispatch-preset-field-label">
                        {t('entity.drawer.effort')}:{' '}
                        <strong>
                          {displayedEffort ? (EFFORT_LABELS[displayedEffort] ?? displayedEffort) : t('pickers.default')}
                        </strong>
                      </span>
                      <EffortSlider
                        levels={customEfforts}
                        value={customEffort}
                        onChange={(val) => setCustomEffort(val)}
                        onPreview={(val) => setEffortPreview(val)}
                      />
                    </div>
                  )}

                  <div className="dispatch-preset-save-row">
                    <input
                      type="text"
                      className="dispatch-preset-name-input"
                      data-testid="dispatch-preset-name-input"
                      placeholder={t('dispatchPreset.namePlaceholder')}
                      value={presetName}
                      onChange={(e) => setPresetName(e.target.value)}
                    />
                    <button
                      type="button"
                      className="ghost dispatch-preset-save-btn"
                      data-testid="dispatch-preset-save-btn"
                      disabled={savingPreset || !customAgent}
                      onClick={() => void handleSaveCustomPreset()}
                    >
                      {savingPreset ? t('common.loading') : t('dispatchPreset.saveNew')}
                    </button>
                  </div>
                </div>
              </div>
            )}
          </div>

          {effectiveError && (
            <p className="dispatch-preset-error" role="alert" data-testid="dispatch-preset-error">
              {effectiveError}
            </p>
          )}
        </div>

        <footer className="dispatch-preset-foot">
          <div className="dispatch-preset-scope-row">
            <div className="dispatch-preset-scope-group" role="radiogroup" aria-label={t('dispatchPreset.scopeLabel')}>
              {(requireObjective ? (['once', 'thread', 'global'] as const) : (['thread', 'global'] as const)).map((item) => (
                <button
                  key={item}
                  type="button"
                  role="radio"
                  aria-checked={scope === item}
                  className={`dispatch-preset-scope-btn${scope === item ? ' is-active' : ''}`}
                  data-testid={`dispatch-preset-scope-${item}`}
                  onClick={() => setScope(item)}
                >
                  {t(`dispatchPreset.scope.${item}`)}
                </button>
              ))}
            </div>
            <label className="dispatch-preset-auto-check">
              <input
                type="checkbox"
                checked={autoDispatch}
                data-testid="dispatch-preset-auto-checkbox"
                onChange={(e) => setAutoDispatch(e.target.checked)}
              />
              <span>{t('dispatchPreset.autoRemember')}</span>
            </label>
          </div>

          <div className="dispatch-preset-actions">
            <button type="button" className="ghost" disabled={busy} onClick={onClose}>
              {t('common.cancel')}
            </button>
            <button
              type="button"
              className="primary"
              data-testid="dispatch-preset-submit"
              disabled={busy || savingPreset || availableAgents.length === 0}
              onClick={() => void submitSelection()}
            >
              {busy
                ? t('mainConv.dock.dispatching')
                : requireObjective
                  ? t('dispatchPreset.confirmDispatch')
                  : t('dispatchPreset.confirmSave')}
            </button>
          </div>
        </footer>
      </div>
    </div>
  );
}
