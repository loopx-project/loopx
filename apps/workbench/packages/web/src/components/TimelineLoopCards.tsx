import { useEffect, useId, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import {
  buildBuiltinDispatchPresets,
  builtinPresetId,
  EMPTY_DISPATCH_PRESET_SETTINGS,
  normalizeDispatchPermissionForAgent,
  orderDispatchPresets,
  supportedDispatchPermissionModes,
  type DispatchPreset,
  type DispatchPresetSettings,
  type OrderedDispatchPreset,
} from '../../../daemon/src/dispatch-presets';
import type {
  AgentInfo,
  ModelOption,
  StewardPlanRememberScope,
  StewardPlanTaskOverride,
  StewardSupervisionEventRecord,
  StewardTaskPermissionMode,
  StewardTaskRecord,
} from '../api';
import { t } from '../i18n';
import type { EntityLinkIndex } from '../markdown-links';
import { cleanReadableSummary, recordLoopTaskSeen, type ClassifiedLoopTask } from '../loopx/supervision';
import { formatPatrolEventDisplay, type TimelineOverlayEntry } from '../loopx/timeline-stream';
import { EFFORT_LABELS } from '../permissions';
import { clockLabel } from '../timeline';
import type { DispatchPresetSaveScope } from './DispatchPresetDialog';
import { EntityMarkdown, type EntityTarget } from './EntityMarkdown';
import { taskPermissionLabel, taskWorkspaceName } from './LoopInlineTaskCards';
import { effortsForModel, ModelPicker } from './Pickers';
import { Popover } from './Popover';
import {
  AgentMark,
  IconAgent,
  IconCheck,
  IconChevron,
  IconClose,
  IconEye,
  IconFolder,
  IconHand,
  IconList,
  IconPlus,
  IconShield,
  IconShieldAlert,
  IconWorktree,
} from './icons';

export interface PlanCardTaskDraft {
  id: string;
  title: string;
  objective: string;
  presetId: string | null;
  agent: string;
  model: string | null;
  effort: string | null;
  permissionMode: StewardTaskPermissionMode;
  workspace: 'new' | 'shared' | 'readonly';
}

export interface TimelinePlanCardSubmit {
  mode: 'approval' | 'draft';
  planId: string | null;
  tasks: PlanCardTaskDraft[];
  overrides: StewardPlanTaskOverride[];
  remember: DispatchPresetSaveScope;
  rememberScope: StewardPlanRememberScope;
  primaryPreset: DispatchPreset | null;
}

function permissionChipLabel(mode: StewardTaskPermissionMode): string {
  if (mode === 'read_only') return t('mainConv.dock.permReadOnly');
  if (mode === 'ask') return t('mainConv.dock.permAsk');
  if (mode === 'full_access') return t('mainConv.dock.permFullAccess');
  return t('mainConv.dock.permAutoEdit');
}

function workspaceChipLabel(ws: 'new' | 'shared' | 'readonly'): string {
  if (ws === 'readonly') return t('planCard.workspaceReadonly');
  if (ws === 'shared') return t('planCard.workspaceShared');
  return t('planCard.workspaceNew');
}

export function formatPresetChipLabel(
  item: Pick<PlanCardTaskDraft, 'agent' | 'model' | 'effort'>,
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

function normalizePresetDisplayText(text: string): string {
  return text.trim().replace(/\s+/g, ' ').toLowerCase();
}

/**
 * Formats a preset option for single-line display with strict deduplication:
 * when `preset.name` matches `formatPresetChipLabel(preset)` (case-insensitively),
 * only the single label is shown and `detail` is omitted (`null`).
 */
export function formatPresetOptionDisplay(
  preset: Pick<DispatchPreset, 'name' | 'agent' | 'model' | 'effort'>,
  agents: readonly AgentInfo[],
  modelsByAgent: Record<string, ModelOption[]>,
): { primary: string; detail: string | null } {
  const name = preset.name.trim();
  const detail = formatPresetChipLabel(preset, agents, modelsByAgent).trim();
  if (!name) return { primary: detail || preset.agent, detail: null };
  if (!detail || normalizePresetDisplayText(name) === normalizePresetDisplayText(detail)) {
    return { primary: name, detail: null };
  }
  return { primary: name, detail };
}

const EMPTY_MODELS: Record<string, ModelOption[]> = {};

export interface PlanEditSheetProps {
  mode: 'approval' | 'draft';
  rows: readonly PlanCardTaskDraft[];
  initialTaskIndex?: number;
  agents: readonly AgentInfo[];
  availableAgents: readonly AgentInfo[];
  modelsByAgent: Record<string, ModelOption[]>;
  orderedPresets: readonly OrderedDispatchPreset[];
  defaultPreset: DispatchPreset | null;
  onNeedModels?: (agentId: string) => void;
  onApply: (nextRows: PlanCardTaskDraft[]) => void;
  onClose: () => void;
}

/**
 * Standalone lightweight dispatch settings editor rendered in a top-level Portal overlay:
 * centered compact dialog on desktop (`max-width: 460px`), smooth bottom sheet on mobile.
 */
export function PlanEditSheet({
  mode,
  rows,
  initialTaskIndex = 0,
  agents,
  availableAgents,
  modelsByAgent,
  orderedPresets,
  defaultPreset,
  onNeedModels,
  onApply,
  onClose,
}: PlanEditSheetProps) {
  const titleId = useId();
  const sheetRef = useRef<HTMLDivElement>(null);
  const pressedOutside = useRef(false);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  const [draftRows, setDraftRows] = useState<PlanCardTaskDraft[]>(() => rows.map((row) => ({ ...row })));
  const [activeIdx, setActiveIdx] = useState(() =>
    Math.min(Math.max(0, initialTaskIndex), Math.max(0, rows.length - 1)),
  );

  const normalizePerm = (perm: StewardTaskPermissionMode, agentId: string): StewardTaskPermissionMode =>
    normalizeDispatchPermissionForAgent(perm, agents.find((a) => a.id === agentId));

  // Request model catalogs for available agents when editor opens so model & effort dropdowns hydrate live.
  useEffect(() => {
    if (!onNeedModels) return;
    for (const agent of availableAgents) {
      if (agent.capabilities?.modelCatalog !== false) {
        onNeedModels(agent.id);
      }
    }
  }, [availableAgents, onNeedModels]);

  // Escape dismissal, focus restoration, and body scroll lock on real DOM.
  useEffect(() => {
    if (typeof document === 'undefined') return;
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    sheetRef.current?.focus({ preventScroll: true });
    const prevOverflow = document.body?.style ? document.body.style.overflow : '';
    if (document.body?.style) {
      document.body.style.overflow = 'hidden';
    }
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !e.isComposing && e.keyCode !== 229) {
        // Let an open anchored Popover (Agent/Model/Workspace/Permission) consume Escape first.
        if (document.querySelector('.pop-panel:not(.overview-dock)')) return;
        e.preventDefault();
        e.stopPropagation();
        onCloseRef.current();
      }
    };
    document.addEventListener('keydown', onKeyDown, true);
    return () => {
      document.removeEventListener('keydown', onKeyDown, true);
      if (document.body?.style) {
        document.body.style.overflow = prevOverflow;
      }
      previous?.focus?.({ preventScroll: true });
    };
  }, []);

  const safeIdx = Math.min(activeIdx, Math.max(0, draftRows.length - 1));
  const activeRow = draftRows[safeIdx];
  if (!activeRow) return null;

  const updateActiveRow = (patch: Partial<PlanCardTaskDraft>) => {
    setDraftRows((prev) => prev.map((row, i) => (i === safeIdx ? { ...row, ...patch } : row)));
  };

  const applyPresetToActive = (preset: DispatchPreset) => {
    const normalizedPerm = normalizePerm(preset.permissionMode, preset.agent);
    const nextWorkspace: PlanCardTaskDraft['workspace'] =
      normalizedPerm === 'read_only'
        ? 'readonly'
        : activeRow.workspace === 'readonly'
          ? 'new'
          : activeRow.workspace;
    updateActiveRow({
      presetId: preset.id,
      agent: preset.agent,
      model: preset.model,
      effort: preset.effort,
      permissionMode: normalizedPerm,
      workspace: nextWorkspace,
    });
    onNeedModels?.(preset.agent);
  };

  const addDraftRow = () => {
    if (draftRows.length >= 8) return;
    const agentId = defaultPreset?.agent ?? availableAgents[0]?.id ?? 'codex';
    const permissionMode = normalizePerm(defaultPreset?.permissionMode ?? 'auto_edit', agentId);
    const nextIdx = draftRows.length;
    setDraftRows((prev) => [
      ...prev,
      {
        id: `draft_${Date.now().toString(36)}_${prev.length + 1}`,
        title: '',
        objective: '',
        presetId: defaultPreset?.id ?? null,
        agent: agentId,
        model: defaultPreset?.model ?? null,
        effort: defaultPreset?.effort ?? null,
        permissionMode,
        workspace: permissionMode === 'read_only' ? 'readonly' : 'new',
      },
    ]);
    setActiveIdx(nextIdx);
  };

  const removeDraftRow = (idx: number) => {
    if (draftRows.length <= 1) return;
    setDraftRows((prev) => prev.filter((_, i) => i !== idx));
    setActiveIdx((cur) => (cur >= idx ? Math.max(0, cur - 1) : cur));
  };

  const activeAgentInfo = agents.find((a) => a.id === activeRow.agent);
  const selectableAgents = availableAgents.some((a) => a.id === activeRow.agent)
    ? availableAgents
    : [
        ...availableAgents,
        ...(activeAgentInfo
          ? [activeAgentInfo]
          : [{ id: activeRow.agent, label: activeRow.agent, icon: '', available: true, capabilities: {} } as AgentInfo]),
      ];

  const activeModels = modelsByAgent[activeRow.agent] ?? [];
  const activeEffortFallback = activeAgentInfo?.capabilities?.effortLevels ?? [];
  const supportedPerms = supportedDispatchPermissionModes(activeAgentInfo);
  const supportsReadOnly = supportedPerms.includes('read_only');
  const workspaceOptions: ReadonlyArray<'new' | 'shared' | 'readonly'> = supportsReadOnly
    ? ['new', 'shared', 'readonly']
    : ['new', 'shared'];

  const handleAgentChange = (nextAgent: string) => {
    const nextAgentInfo = agents.find((a) => a.id === nextAgent);
    const nextModels = modelsByAgent[nextAgent] ?? [];
    const nextEfforts = effortsForModel(nextModels, null, nextAgentInfo?.capabilities?.effortLevels ?? []);
    const nextEffort = activeRow.effort && nextEfforts.includes(activeRow.effort) ? activeRow.effort : null;
    const nextPerm = normalizePerm(activeRow.permissionMode, nextAgent);
    const nextWorkspace: PlanCardTaskDraft['workspace'] =
      nextPerm === 'read_only' ? 'readonly' : activeRow.workspace === 'readonly' ? 'new' : activeRow.workspace;
    updateActiveRow({
      presetId: null,
      agent: nextAgent,
      model: null,
      effort: nextEffort,
      permissionMode: nextPerm,
      workspace: nextWorkspace,
    });
    onNeedModels?.(nextAgent);
  };

  const handleModelChange = (nextModel: string | null) => {
    const nextEfforts = effortsForModel(activeModels, nextModel, activeEffortFallback);
    const nextEffort = activeRow.effort && nextEfforts.includes(activeRow.effort) ? activeRow.effort : null;
    updateActiveRow({ presetId: null, model: nextModel, effort: nextEffort });
  };

  const renderWorkspaceIcon = (ws: 'new' | 'shared' | 'readonly', size = 14) =>
    ws === 'new' ? <IconWorktree size={size} /> : ws === 'readonly' ? <IconEye size={size} /> : <IconFolder size={size} />;

  const renderPermissionIcon = (perm: StewardTaskPermissionMode, size = 14) =>
    perm === 'read_only' ? (
      <IconEye size={size} />
    ) : perm === 'ask' ? (
      <IconHand size={size} />
    ) : perm === 'full_access' ? (
      <IconShieldAlert size={size} />
    ) : (
      <IconShield size={size} />
    );

  const handleWorkspaceChange = (ws: PlanCardTaskDraft['workspace']) => {
    if (ws === 'readonly') {
      const nextPerm = normalizePerm('read_only', activeRow.agent);
      updateActiveRow({
        presetId: null,
        workspace: nextPerm === 'read_only' ? 'readonly' : 'new',
        permissionMode: nextPerm,
      });
      return;
    }
    updateActiveRow({
      presetId: null,
      workspace: ws,
      ...(activeRow.permissionMode === 'read_only'
        ? { permissionMode: normalizePerm('auto_edit', activeRow.agent) }
        : {}),
    });
  };

  const handlePermissionChange = (rawPerm: StewardTaskPermissionMode) => {
    const perm = normalizePerm(rawPerm, activeRow.agent);
    const nextWorkspace: PlanCardTaskDraft['workspace'] =
      perm === 'read_only' ? 'readonly' : activeRow.workspace === 'readonly' ? 'new' : activeRow.workspace;
    updateActiveRow({ presetId: null, permissionMode: perm, workspace: nextWorkspace });
  };

  const handleApply = () => {
    const normalized = draftRows.map((row) => {
      const perm = normalizePerm(row.permissionMode, row.agent);
      const workspace: PlanCardTaskDraft['workspace'] =
        perm === 'read_only' ? 'readonly' : row.workspace === 'readonly' ? 'new' : row.workspace;
      return { ...row, permissionMode: perm, workspace };
    });
    onApply(normalized);
  };

  const sheet = (
    <div
      className="plan-edit-scrim"
      data-testid="plan-edit-scrim"
      onPointerDown={(e) => {
        pressedOutside.current = e.target === e.currentTarget;
      }}
      onClick={(e) => {
        if (pressedOutside.current && e.target === e.currentTarget) {
          onClose();
        }
      }}
    >
      <div
        ref={sheetRef}
        tabIndex={-1}
        className="plan-edit-sheet"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        data-testid="plan-edit-sheet"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="plan-edit-handle" aria-hidden="true" />
        <header className="plan-edit-head">
          <h2 id={titleId} className="plan-edit-title">{t('planCard.editTitle')}</h2>
          <button
            type="button"
            className="icon-btn plan-edit-close"
            data-testid="plan-edit-close"
            aria-label={t('common.close')}
            onClick={onClose}
          >
            <IconClose size={15} />
          </button>
        </header>

        <div className="plan-edit-body">
          {(draftRows.length > 1 || mode === 'draft') && (
            <div className="plan-edit-task-bar">
              {draftRows.length > 1 && (
                <div className="plan-edit-task-tabs" role="tablist" aria-label={t('planCard.title')}>
                  {draftRows.map((row, idx) => (
                    <div key={row.id} className={`plan-edit-task-tab-wrap${idx === safeIdx ? ' is-active' : ''}`}>
                      <button
                        type="button"
                        role="tab"
                        aria-selected={idx === safeIdx}
                        className="plan-edit-task-tab"
                        data-testid="plan-edit-task-tab"
                        data-task-index={idx}
                        onClick={() => setActiveIdx(idx)}
                      >
                        <span className="plan-edit-task-tab-num">{idx + 1}.</span>
                        <span className="plan-edit-task-tab-text">{row.title.trim() || t('planCard.taskPlaceholder')}</span>
                      </button>
                      {mode === 'draft' && draftRows.length > 1 && (
                        <button
                          type="button"
                          className="plan-edit-task-tab-del"
                          data-testid="plan-edit-remove-task"
                          aria-label={t('planCard.removeTask')}
                          onClick={() => removeDraftRow(idx)}
                        >
                          <IconClose size={11} />
                        </button>
                      )}
                    </div>
                  ))}
                </div>
              )}
              {mode === 'draft' && draftRows.length < 8 && (
                <button
                  type="button"
                  className="plan-edit-add-task"
                  data-testid="plan-edit-add-task"
                  onClick={addDraftRow}
                >
                  <IconPlus size={12} />
                  <span>{t('planCard.addTask')}</span>
                </button>
              )}
            </div>
          )}

          {mode === 'draft' && (
            <div className="plan-edit-field">
              <label htmlFor={`${titleId}-task-title`} className="plan-edit-label">
                {t('planCard.taskTitleLabel')}
              </label>
              <input
                id={`${titleId}-task-title`}
                type="text"
                className="plan-edit-control"
                data-testid="plan-edit-title-input"
                placeholder={t('planCard.taskPlaceholder')}
                value={activeRow.title}
                onChange={(e) => updateActiveRow({ title: e.target.value, objective: e.target.value })}
              />
            </div>
          )}

          {orderedPresets.length > 0 && (
            <div className="plan-edit-section">
              <span className="plan-edit-label">{t('planCard.presetsLabel')}</span>
              <div
                className="plan-edit-presets"
                role="listbox"
                aria-label={t('planCard.presetsLabel')}
                data-testid="plan-edit-presets"
              >
                {orderedPresets.map((entry) => {
                  const presetPerm = normalizePerm(entry.preset.permissionMode, entry.preset.agent);
                  const selected =
                    entry.preset.id === activeRow.presetId ||
                    (activeRow.presetId === null &&
                      entry.preset.agent === activeRow.agent &&
                      (entry.preset.model ?? null) === (activeRow.model ?? null) &&
                      (entry.preset.effort ?? null) === (activeRow.effort ?? null) &&
                      presetPerm === activeRow.permissionMode);
                  const pAgent = agents.find((a) => a.id === entry.preset.agent);
                  const display = formatPresetOptionDisplay(entry.preset, agents, modelsByAgent);
                  return (
                    <button
                      key={entry.preset.id}
                      type="button"
                      role="option"
                      aria-selected={selected}
                      className={`plan-edit-preset-item${selected ? ' is-selected' : ''}`}
                      data-testid="plan-edit-preset-option"
                      data-preset-id={entry.preset.id}
                      onClick={() => applyPresetToActive(entry.preset)}
                    >
                      <span className="plan-edit-preset-left">
                        <span className="plan-edit-preset-icon" aria-hidden="true">
                          {pAgent?.icon ? <AgentMark path={pAgent.icon} size={13} /> : <IconAgent size={13} />}
                        </span>
                        <span className="plan-edit-preset-name" data-testid="plan-edit-preset-name">
                          {display.primary}
                        </span>
                        {display.detail && (
                          <span className="plan-edit-preset-detail" data-testid="plan-edit-preset-detail">
                            {display.detail}
                          </span>
                        )}
                      </span>
                      {selected && (
                        <span className="plan-edit-preset-check" aria-hidden="true">
                          <IconCheck size={14} />
                        </span>
                      )}
                    </button>
                  );
                })}
              </div>
            </div>
          )}

          <div className="plan-edit-fields">
            <div className="plan-edit-field">
              <span className="plan-edit-label">
                {t('planCard.agentLabel')} · {t('planCard.modelLabel')}
              </span>
              <div className="plan-edit-composer-bar" data-testid="plan-edit-composer-bar">
                <Popover
                  label={t('planCard.agentLabel')}
                  align="start"
                  placement="below"
                  panelClassName="plan-edit-pop-panel"
                  triggerClassName="context-btn agent-btn plan-edit-agent-trigger"
                  triggerTestId="plan-edit-agent"
                  trigger={
                    <>
                      {activeAgentInfo?.icon ? (
                        <AgentMark path={activeAgentInfo.icon} size={14} />
                      ) : (
                        <IconAgent size={14} />
                      )}
                      <span>{activeAgentInfo?.label ?? activeRow.agent}</span>
                      <IconChevron size={12} open />
                    </>
                  }
                >
                  {(close) => (
                    <>
                      <div className="pop-title">{t('pickers.whichAgent')}</div>
                      {selectableAgents.map((agent) => {
                        const checked = agent.id === activeRow.agent;
                        return (
                          <button
                            key={agent.id}
                            type="button"
                            role="menuitemradio"
                            aria-checked={checked}
                            className="pop-item compact"
                            data-testid="plan-edit-agent-option"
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

                <div className="plan-edit-model-slot" data-testid="plan-edit-model-picker">
                  <ModelPicker
                    catalog={activeAgentInfo?.capabilities?.modelCatalog}
                    models={activeModels}
                    model={activeRow.model === 'default' ? null : activeRow.model}
                    efforts={activeEffortFallback}
                    effort={activeRow.effort}
                    quietFor={activeAgentInfo?.label ?? activeRow.agent}
                    onOpen={() => onNeedModels?.(activeRow.agent)}
                    onModel={handleModelChange}
                    onEffort={(nextEffort) => updateActiveRow({ presetId: null, effort: nextEffort })}
                  />
                </div>
              </div>
            </div>

            <div className="plan-edit-grid is-two">
              <div className="plan-edit-field">
                <span className="plan-edit-label">{t('planCard.workspaceLabel')}</span>
                <Popover
                  label={t('planCard.workspaceLabel')}
                  align="start"
                  placement="below"
                  panelClassName="plan-edit-pop-panel"
                  triggerClassName="plan-edit-select-trigger"
                  triggerTestId="plan-edit-workspace"
                  trigger={
                    <>
                      <span className="plan-edit-trigger-main">
                        <span className="plan-edit-trigger-icon" aria-hidden="true">
                          {renderWorkspaceIcon(
                            workspaceOptions.includes(activeRow.workspace) ? activeRow.workspace : workspaceOptions[0]!,
                          )}
                        </span>
                        <span className="plan-edit-trigger-text">
                          {workspaceChipLabel(
                            workspaceOptions.includes(activeRow.workspace) ? activeRow.workspace : workspaceOptions[0]!,
                          )}
                        </span>
                      </span>
                      <IconChevron size={12} open />
                    </>
                  }
                >
                  {(close) => (
                    <>
                      <div className="pop-title">{t('planCard.workspaceLabel')}</div>
                      {workspaceOptions.map((ws) => {
                        const checked = activeRow.workspace === ws;
                        return (
                          <button
                            key={ws}
                            type="button"
                            role="menuitemradio"
                            aria-checked={checked}
                            className="pop-item compact"
                            data-testid="plan-edit-workspace-option"
                            data-workspace={ws}
                            onClick={() => {
                              handleWorkspaceChange(ws);
                              close();
                            }}
                          >
                            <span className="pop-item-icon">{renderWorkspaceIcon(ws, 15)}</span>
                            <span className="pop-item-text">
                              <span className="pop-item-label">{workspaceChipLabel(ws)}</span>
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
              </div>

              <div className="plan-edit-field">
                <span className="plan-edit-label">{t('planCard.permissionLabel')}</span>
                <Popover
                  label={t('planCard.permissionLabel')}
                  align="end"
                  placement="below"
                  panelClassName="plan-edit-pop-panel"
                  triggerClassName="plan-edit-select-trigger"
                  triggerTestId="plan-edit-permission"
                  trigger={
                    <>
                      <span className="plan-edit-trigger-main">
                        <span className="plan-edit-trigger-icon" aria-hidden="true">
                          {renderPermissionIcon(
                            supportedPerms.includes(activeRow.permissionMode) ? activeRow.permissionMode : supportedPerms[0]!,
                          )}
                        </span>
                        <span className="plan-edit-trigger-text">
                          {permissionChipLabel(
                            supportedPerms.includes(activeRow.permissionMode) ? activeRow.permissionMode : supportedPerms[0]!,
                          )}
                        </span>
                      </span>
                      <IconChevron size={12} open />
                    </>
                  }
                >
                  {(close) => (
                    <>
                      <div className="pop-title">{t('planCard.permissionLabel')}</div>
                      {supportedPerms.map((perm) => {
                        const checked = activeRow.permissionMode === perm;
                        return (
                          <button
                            key={perm}
                            type="button"
                            role="menuitemradio"
                            aria-checked={checked}
                            className="pop-item compact"
                            data-testid="plan-edit-permission-option"
                            data-permission={perm}
                            onClick={() => {
                              handlePermissionChange(perm);
                              close();
                            }}
                          >
                            <span className="pop-item-icon">{renderPermissionIcon(perm, 15)}</span>
                            <span className="pop-item-text">
                              <span className="pop-item-label">{permissionChipLabel(perm)}</span>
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
              </div>
            </div>
          </div>
        </div>

        <footer className="plan-edit-foot">
          <button
            type="button"
            className="timeline-plan-btn is-subtle"
            data-testid="plan-edit-cancel"
            onClick={onClose}
          >
            {t('common.cancel')}
          </button>
          <button
            type="button"
            className="timeline-plan-btn is-primary"
            data-testid="plan-edit-done"
            onClick={handleApply}
          >
            {t('planCard.done')}
          </button>
        </footer>
      </div>
    </div>
  );

  const canPortal =
    typeof document !== 'undefined' &&
    typeof HTMLElement !== 'undefined' &&
    document.body instanceof HTMLElement;
  return canPortal ? createPortal(sheet, document.body) : sheet;
}

/**
 * In-timeline Dispatch Plan Card: minimalist default-value card anchored in the conversation stream.
 * Shows one quiet default per dimension (Agent/model, workspace, permission) as borderless neutral pills,
 * with a clean Start / Edit / Cancel footer and a standalone `PlanEditSheet` overlay for adjustments.
 */
export function TimelinePlanCard({
  mode,
  planId = null,
  initialTasks,
  initialDraftTitle = '',
  threadId = '',
  agents,
  modelsByAgent = EMPTY_MODELS,
  settings: rawSettings = EMPTY_DISPATCH_PRESET_SETTINGS,
  createdAt,
  onNeedModels,
  onConfirm,
  onCancel,
}: {
  mode: 'approval' | 'draft';
  planId?: string | null;
  initialTasks?: readonly ClassifiedLoopTask[];
  initialDraftTitle?: string;
  threadId?: string;
  agents: readonly AgentInfo[];
  modelsByAgent?: Record<string, ModelOption[]>;
  settings?: DispatchPresetSettings;
  createdAt?: string;
  onNeedModels?: (agentId: string) => void;
  onConfirm: (payload: TimelinePlanCardSubmit) => Promise<void> | void;
  onCancel: (planId: string | null) => Promise<void> | void;
}) {
  const settings = rawSettings ?? EMPTY_DISPATCH_PRESET_SETTINGS;
  const availableAgents = useMemo(() => {
    const live = agents.filter((a) => !a.hidden && a.available);
    return live.length ? live : agents.filter((a) => !a.hidden);
  }, [agents]);
  const availableAgentIds = useMemo(() => new Set(availableAgents.map((a) => a.id)), [availableAgents]);

  const builtinPresets = useMemo(
    () =>
      buildBuiltinDispatchPresets(availableAgents, modelsByAgent, {
        primaryModelFallback: t('dispatchPreset.primaryModel'),
        effortLabel: (effort) => EFFORT_LABELS[effort] ?? effort,
      }),
    [availableAgents, modelsByAgent],
  );

  const orderedPresets = useMemo(
    () =>
      orderDispatchPresets(settings.customPresets, builtinPresets, {
        threadDefaultPresetId: threadId ? (settings.threadDefaults[threadId] ?? null) : null,
        globalDefaultPresetId: settings.globalDefaultPresetId ?? null,
        availableAgentIds,
      }),
    [settings.customPresets, settings.threadDefaults, settings.globalDefaultPresetId, builtinPresets, threadId, availableAgentIds],
  );

  const defaultPreset = orderedPresets[0]?.preset ?? null;
  const normalizePerm = (perm: StewardTaskPermissionMode, agentId: string): StewardTaskPermissionMode =>
    normalizeDispatchPermissionForAgent(perm, agents.find((a) => a.id === agentId));

  const [rows, setRows] = useState<PlanCardTaskDraft[]>(() => {
    if (mode === 'approval' && initialTasks && initialTasks.length > 0) {
      return initialTasks.map(({ task }) => {
        const matched = orderedPresets.find(
          (entry) =>
            entry.preset.agent === task.agent &&
            (entry.preset.model ?? null) === (task.model ?? null) &&
            (entry.preset.effort ?? null) === (task.effort ?? null),
        );
        const agentId = task.agent || defaultPreset?.agent || availableAgents[0]?.id || 'codex';
        const rawPerm: StewardTaskPermissionMode = task.permissionMode ?? (task.readonly ? 'read_only' : 'auto_edit');
        const permissionMode = normalizePerm(rawPerm, agentId);
        const workspace: PlanCardTaskDraft['workspace'] =
          permissionMode === 'read_only'
            ? 'readonly'
            : task.workspacePolicy === 'existing' || task.workspacePolicy === 'existing_queue'
              ? 'shared'
              : task.workspacePolicy === 'new'
                ? 'new'
                : 'new';
        return {
          id: task.id,
          title: task.title,
          objective: task.objective || task.title,
          presetId: matched?.preset.id ?? null,
          agent: agentId,
          model: task.agent ? (task.model ?? null) : (defaultPreset?.model ?? null),
          effort: task.agent ? (task.effort ?? null) : (defaultPreset?.effort ?? null),
          permissionMode,
          workspace,
        };
      });
    }
    const baseTitle = initialDraftTitle.trim();
    const agentId = defaultPreset?.agent ?? availableAgents[0]?.id ?? 'codex';
    const permissionMode = normalizePerm(defaultPreset?.permissionMode ?? 'auto_edit', agentId);
    return [
      {
        id: `draft_${Date.now().toString(36)}`,
        title: baseTitle,
        objective: baseTitle,
        presetId: defaultPreset?.id ?? null,
        agent: agentId,
        model: defaultPreset?.model ?? null,
        effort: defaultPreset?.effort ?? null,
        permissionMode,
        workspace: permissionMode === 'read_only' ? 'readonly' : 'new',
      },
    ];
  });

  const [rememberChecked, setRememberChecked] = useState(false);
  const [rememberTarget, setRememberTarget] = useState<'thread' | 'global'>('thread');
  const [editSheetIdx, setEditSheetIdx] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const updateRow = (idx: number, patch: Partial<PlanCardTaskDraft>) => {
    setRows((prev) => prev.map((row, i) => (i === idx ? { ...row, ...patch } : row)));
  };

  const addDraftTask = () => {
    const agentId = defaultPreset?.agent ?? availableAgents[0]?.id ?? 'codex';
    const permissionMode = normalizePerm(defaultPreset?.permissionMode ?? 'auto_edit', agentId);
    setRows((prev) => [
      ...prev,
      {
        id: `draft_${Date.now().toString(36)}_${prev.length + 1}`,
        title: '',
        objective: '',
        presetId: defaultPreset?.id ?? null,
        agent: agentId,
        model: defaultPreset?.model ?? null,
        effort: defaultPreset?.effort ?? null,
        permissionMode,
        workspace: permissionMode === 'read_only' ? 'readonly' : 'new',
      },
    ]);
  };

  const removeDraftTask = (idx: number) => {
    setRows((prev) => (prev.length <= 1 ? prev : prev.filter((_, i) => i !== idx)));
  };

  const hasWritableTask = rows.some((row) => row.permissionMode !== 'read_only' && row.workspace !== 'readonly');

  const handleConfirm = async () => {
    if (busy) return;
    const validRows = rows
      .map((row) => {
        const normalizedPerm = normalizePerm(row.permissionMode, row.agent);
        const workspace: PlanCardTaskDraft['workspace'] =
          normalizedPerm === 'read_only'
            ? 'readonly'
            : row.workspace === 'readonly'
              ? 'new'
              : row.workspace;
        return {
          ...row,
          title: row.title.trim(),
          objective: (row.objective || row.title).trim(),
          permissionMode: normalizedPerm,
          workspace,
        };
      })
      .filter((row) => row.title.length > 0);
    if (validRows.length === 0) {
      setError(t('planCard.emptyTitleError'));
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const validHasWritable = validRows.some(
        (row) => row.permissionMode !== 'read_only' && row.workspace !== 'readonly',
      );
      const effectiveRememberScope: StewardPlanRememberScope =
        validHasWritable && rememberChecked ? rememberTarget : 'none';
      const effectiveRemember: DispatchPresetSaveScope =
        effectiveRememberScope === 'none' ? 'once' : effectiveRememberScope;
      const primaryRow =
        validRows.find((row) => row.permissionMode !== 'read_only' && row.workspace !== 'readonly') ??
        validRows[0]!;
      const matchedPreset =
        orderedPresets.find((entry) => entry.preset.id === primaryRow.presetId)?.preset ??
        orderedPresets.find(
          (entry) =>
            entry.preset.agent === primaryRow.agent &&
            (entry.preset.model ?? null) === (primaryRow.model ?? null) &&
            (entry.preset.effort ?? null) === (primaryRow.effort ?? null),
        )?.preset ??
        null;
      const primaryPreset: DispatchPreset | null = matchedPreset
        ? {
            ...matchedPreset,
            agent: primaryRow.agent,
            model: primaryRow.model,
            effort: primaryRow.effort,
            permissionMode: primaryRow.permissionMode,
          }
        : {
            id: builtinPresetId(primaryRow.agent),
            name: formatPresetChipLabel(primaryRow, agents, modelsByAgent) || primaryRow.agent,
            agent: primaryRow.agent,
            model: primaryRow.model,
            effort: primaryRow.effort,
            permissionMode: primaryRow.permissionMode,
            builtin: true,
          };
      const overrides: StewardPlanTaskOverride[] = validRows.map((row) => ({
        taskId: row.id,
        agent: row.agent,
        model: row.model,
        effort: row.effort,
        permissionMode: row.permissionMode,
        readonly: row.permissionMode === 'read_only',
        workspace:
          row.workspace === 'readonly' || row.permissionMode === 'read_only'
            ? 'none'
            : row.workspace === 'shared'
              ? 'existing_queue'
              : 'new',
      }));
      await onConfirm({
        mode,
        planId,
        tasks: validRows,
        overrides,
        remember: effectiveRemember,
        rememberScope: effectiveRememberScope,
        primaryPreset,
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const handleCancel = async () => {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await onCancel(planId);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const timeStr = createdAt ? clockLabel(createdAt) : '';
  const activeCount = rows.filter((r) => r.title.trim().length > 0).length || rows.length;
  const isMultiTask = rows.length > 1;
  const headerLabel = mode === 'draft' ? t('planCard.title') : t('planCard.startLikeThis');

  return (
    <div
      className="row timeline-plan-row"
      data-testid="timeline-plan-card"
      data-plan-mode={mode}
      data-plan-id={planId ?? undefined}
    >
      <section className="timeline-plan-card" aria-label={headerLabel}>
        <header className="timeline-plan-head">
          <div className="timeline-plan-head-left">
            <span className="timeline-plan-eyebrow-icon" aria-hidden="true">
              <IconList size={13} />
            </span>
            <span className="timeline-plan-eyebrow">{headerLabel}</span>
            {isMultiTask && (
              <span className="timeline-plan-count" data-testid="plan-card-task-count">
                · {t('planCard.taskCount', rows.length)}
              </span>
            )}
          </div>
          <div className="timeline-plan-head-right">
            {mode === 'draft' && rows.length < 8 && (
              <button
                type="button"
                className="timeline-plan-add-btn"
                data-testid="plan-card-add-task"
                disabled={busy}
                onClick={addDraftTask}
              >
                <IconPlus size={12} />
                <span>{t('planCard.addTask')}</span>
              </button>
            )}
            {timeStr && <time className="timeline-plan-time" dateTime={createdAt}>{timeStr}</time>}
          </div>
        </header>

        <div className="timeline-plan-list">
          {rows.map((row, idx) => {
            const agentInfo = agents.find((a) => a.id === row.agent);
            const presetText = formatPresetChipLabel(row, agents, modelsByAgent);
            const workspaceText = workspaceChipLabel(row.workspace);
            const permText = permissionChipLabel(row.permissionMode);

            return (
              <div key={row.id} className="timeline-plan-task" data-testid="plan-card-task" data-task-index={idx}>
                <div className="timeline-plan-task-top">
                  {isMultiTask && (
                    <span className="timeline-plan-num" data-testid="plan-card-task-num" aria-hidden="true">
                      {idx + 1}.
                    </span>
                  )}
                  {mode === 'draft' ? (
                    <input
                      type="text"
                      className="timeline-plan-title-input"
                      data-testid="plan-card-task-input"
                      aria-label={t('planCard.taskPlaceholder')}
                      placeholder={t('planCard.taskPlaceholder')}
                      value={row.title}
                      disabled={busy}
                      onChange={(e) => {
                        const val = e.target.value;
                        updateRow(idx, { title: val, objective: val });
                        if (error) setError(null);
                      }}
                    />
                  ) : (
                    <span className="timeline-plan-task-title">{row.title}</span>
                  )}
                  {mode === 'draft' && isMultiTask && (
                    <button
                      type="button"
                      className="icon-btn timeline-plan-remove"
                      aria-label={t('planCard.removeTask')}
                      disabled={busy}
                      onClick={() => removeDraftTask(idx)}
                    >
                      <IconClose size={13} />
                    </button>
                  )}
                </div>

                <div className="timeline-plan-chips">
                  <button
                    type="button"
                    className="timeline-plan-chip"
                    data-testid="plan-card-preset-chip"
                    title={t('planCard.editChipHint')}
                    disabled={busy}
                    onClick={() => setEditSheetIdx(idx)}
                  >
                    <span className="timeline-plan-chip-icon" aria-hidden="true">
                      {agentInfo?.icon ? <AgentMark path={agentInfo.icon} size={12} /> : <IconAgent size={12} />}
                    </span>
                    <span className="timeline-plan-chip-text">{presetText || t('planCard.presetPlaceholder')}</span>
                  </button>

                  <button
                    type="button"
                    className="timeline-plan-chip"
                    data-testid="plan-card-workspace-chip"
                    title={t('planCard.editChipHint')}
                    disabled={busy}
                    onClick={() => setEditSheetIdx(idx)}
                  >
                    <span className="timeline-plan-chip-icon" aria-hidden="true">
                      {row.workspace === 'new' ? (
                        <IconWorktree size={12} />
                      ) : row.workspace === 'readonly' ? (
                        <IconEye size={12} />
                      ) : (
                        <IconFolder size={12} />
                      )}
                    </span>
                    <span className="timeline-plan-chip-text">{workspaceText}</span>
                  </button>

                  <button
                    type="button"
                    className="timeline-plan-chip"
                    data-testid="plan-card-permission-chip"
                    title={t('planCard.editChipHint')}
                    disabled={busy}
                    onClick={() => setEditSheetIdx(idx)}
                  >
                    <span className="timeline-plan-chip-text">{permText}</span>
                  </button>
                </div>
              </div>
            );
          })}
        </div>

        {error && (
          <p className="timeline-plan-error" role="alert" data-testid="plan-card-error">
            {error}
          </p>
        )}

        {hasWritableTask && (
          <div className="timeline-plan-remember-row" data-testid="plan-card-remember-row">
            <label className="timeline-plan-remember-check">
              <input
                type="checkbox"
                checked={rememberChecked}
                data-testid="plan-card-remember-checkbox"
                disabled={busy}
                onChange={(e) => setRememberChecked(e.target.checked)}
              />
              <span className="timeline-plan-remember-text">
                {rememberChecked && rememberTarget === 'global'
                  ? t('planCard.rememberAutoGlobal')
                  : t('planCard.rememberAutoThread')}
              </span>
            </label>
            {rememberChecked && (
              <button
                type="button"
                className="timeline-plan-scope-link"
                data-testid="plan-card-remember-scope-toggle"
                data-remember-target={rememberTarget}
                disabled={busy}
                onClick={() => setRememberTarget((cur) => (cur === 'thread' ? 'global' : 'thread'))}
              >
                <span className="timeline-plan-scope-dot" aria-hidden="true">·</span>
                <span>
                  {rememberTarget === 'thread'
                    ? t('planCard.switchToGlobal')
                    : t('planCard.switchToThread')}
                </span>
              </button>
            )}
          </div>
        )}

        <footer className="timeline-plan-actions">
          <button
            type="button"
            className="timeline-plan-btn is-primary"
            data-testid="plan-card-start"
            disabled={busy}
            onClick={() => void handleConfirm()}
          >
            {busy ? t('planCard.starting') : t('planCard.startDispatch', activeCount)}
          </button>
          <button
            type="button"
            className="timeline-plan-btn is-secondary"
            data-testid="plan-card-edit"
            disabled={busy}
            onClick={() => setEditSheetIdx(0)}
          >
            {t('planCard.edit')}
          </button>
          <button
            type="button"
            className="timeline-plan-btn is-subtle"
            data-testid="plan-card-cancel"
            disabled={busy}
            onClick={() => void handleCancel()}
          >
            {t('common.cancel')}
          </button>
        </footer>
      </section>

      {editSheetIdx !== null && (
        <PlanEditSheet
          mode={mode}
          rows={rows}
          initialTaskIndex={editSheetIdx}
          agents={agents}
          availableAgents={availableAgents}
          modelsByAgent={modelsByAgent}
          orderedPresets={orderedPresets}
          defaultPreset={defaultPreset}
          onNeedModels={onNeedModels}
          onApply={(nextRows) => {
            setRows(nextRows);
            setEditSheetIdx(null);
            if (error) setError(null);
          }}
          onClose={() => setEditSheetIdx(null)}
        />
      )}
    </div>
  );
}

function isFreshTask(task: StewardTaskRecord): boolean {
  if (task.status !== 'running' && task.status !== 'queued_workspace') return false;
  if (task.resultSummary || task.errorMessage) return false;
  const createdMs = Date.parse(task.createdAt);
  if (!Number.isFinite(createdMs)) return false;
  return Date.now() - createdMs < 90_000;
}

function dispatchReason(item: ClassifiedLoopTask): { tone: 'error' | 'warn'; text: string } | null {
  const { task, stateKey } = item;
  if (stateKey === 'failed' || stateKey === 'cancelled') {
    const text = cleanReadableSummary(task.errorMessage) || cleanReadableSummary(task.resultSummary) || t(`mainConv.dock.status.${stateKey}`);
    return { tone: 'error', text };
  }
  if (stateKey === 'queued_workspace') {
    const pos = task.workspaceResolved?.queuePosition;
    const text = pos && pos > 0
      ? t('mainConv.timeline.queuedPosition', pos)
      : t('mainConv.timeline.queuedGeneric');
    return { tone: 'warn', text };
  }
  if (stateKey === 'waiting') {
    const text = cleanReadableSummary(task.errorMessage) || cleanReadableSummary(task.resultSummary) || t('mainConv.timeline.waitingApproval');
    return { tone: 'warn', text };
  }
  return null;
}

export function TimelineDispatchCard({
  item,
  agents,
  onOpenThread,
  onOpenTaskDetail,
  onOpenApprovals,
}: {
  item: ClassifiedLoopTask;
  agents: readonly AgentInfo[];
  onOpenThread: (threadId: string) => void;
  onOpenTaskDetail?: (taskId: string) => void;
  onOpenApprovals?: () => void;
}) {
  const { task, stateKey, tone, activeGrant } = item;
  const agent = agents.find((a) => a.id === task.agent);
  const agentLabel = agent?.label ?? task.agent;
  const permLabel = taskPermissionLabel(task);
  const workspace = taskWorkspaceName(task);
  const statusLabel = isFreshTask(task) && stateKey === 'running'
    ? t('mainConv.timeline.newTask')
    : t(`mainConv.dock.status.${stateKey}`);
  const timeStr = task.createdAt ? clockLabel(task.createdAt) : '';
  const reason = dispatchReason(item);
  const effortLabel = task.effort ? (EFFORT_LABELS[task.effort] ?? task.effort) : null;

  const handlePrimaryClick = () => {
    if (task.threadId) {
      recordLoopTaskSeen({
        taskId: task.id,
        threadId: task.threadId,
        settledAt: task.settledAt || task.updatedAt,
      });
      onOpenThread(task.threadId);
    } else if (onOpenTaskDetail) {
      onOpenTaskDetail(task.id);
    } else {
      onOpenApprovals?.();
    }
  };

  return (
    <div
      className={`row timeline-dispatch-row is-${tone}`}
      data-testid="timeline-dispatch-card"
      data-task-id={task.id}
      data-child-thread-id={task.threadId ?? undefined}
      data-task-state={stateKey}
    >
      <div className={`timeline-dispatch-card is-${tone}`}>
        <div className="timeline-dispatch-main">
          <button
            type="button"
            className="timeline-dispatch-hit"
            onClick={handlePrimaryClick}
          >
            <span className="timeline-dispatch-line">
              <span className="timeline-dispatch-branch" aria-hidden="true">↳</span>
              <span className={`loop-inline-dot is-${tone}`} aria-hidden="true" />
              <span className="timeline-dispatch-title">{task.title}</span>
              <span className="timeline-dispatch-sep" aria-hidden="true">·</span>
              <span className={`timeline-dispatch-status is-${tone}`}>{statusLabel}</span>
              {activeGrant && (
                <span className="loop-inline-task-sup-chip" data-testid="loop-inline-task-supervised">
                  <IconCheck size={10} />
                  <span>{t('mainConv.sup.activeShort')}</span>
                </span>
              )}
              {timeStr && (
                <>
                  <span className="timeline-dispatch-sep" aria-hidden="true">·</span>
                  <time className="timeline-dispatch-time" dateTime={task.createdAt}>{timeStr}</time>
                </>
              )}
              <span className="timeline-dispatch-arrow" aria-hidden="true">↗</span>
            </span>

            <span className="timeline-dispatch-meta">
              <span className="loop-inline-task-agent">
                {agent?.icon && (
                  <span className="loop-inline-task-agent-icon" aria-hidden="true">
                    <AgentMark path={agent.icon} size={11} />
                  </span>
                )}
                <span>{agentLabel}</span>
              </span>
              {task.model && (
                <>
                  <span className="loop-inline-task-sep" aria-hidden="true">·</span>
                  <span className="timeline-dispatch-model">{task.model}</span>
                </>
              )}
              {effortLabel && (
                <>
                  <span className="loop-inline-task-sep" aria-hidden="true">·</span>
                  <span>{effortLabel}</span>
                </>
              )}
              {permLabel && (
                <>
                  <span className="loop-inline-task-sep" aria-hidden="true">·</span>
                  <span className="loop-inline-task-perm">{permLabel}</span>
                </>
              )}
              {workspace && (
                <>
                  <span className="loop-inline-task-sep" aria-hidden="true">·</span>
                  <span className="loop-inline-task-ws">{workspace}</span>
                </>
              )}
            </span>
          </button>

          {onOpenTaskDetail && (
            <button
              type="button"
              className="timeline-dispatch-detail-btn"
              data-testid="timeline-dispatch-detail-btn"
              aria-label={t('mainConv.timeline.inspectTask')}
              title={t('mainConv.timeline.inspectTask')}
              onClick={() => onOpenTaskDetail(task.id)}
            >
              {t('mainConv.timeline.detailShort')}
            </button>
          )}
        </div>

        {reason && (
          <div
            className={`timeline-dispatch-reason is-${reason.tone}`}
            data-testid="timeline-dispatch-reason"
            role={reason.tone === 'error' ? 'alert' : 'status'}
          >
            {reason.text}
          </div>
        )}
      </div>
    </div>
  );
}

export function TimelinePatrolCard({
  event,
  taskTitle,
  entityIndex,
  onOpenEntity,
  onOpenThread,
}: {
  event: StewardSupervisionEventRecord;
  taskTitle?: string | null;
  entityIndex?: EntityLinkIndex | null;
  onOpenEntity?: (target: EntityTarget) => void;
  onOpenThread?: (threadId: string) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const formatted = formatPatrolEventDisplay(event, taskTitle);
  if (!formatted.summary) return null;
  const timeStr = event.createdAt ? clockLabel(event.createdAt) : '';

  return (
    <div className="row timeline-patrol-row" data-testid="timeline-patrol-card" data-patrol-id={event.id} data-patrol-kind={event.kind}>
      <aside className={`wb-patrol-card is-inline is-${formatted.tone}`} data-testid="wb-patrol-card" aria-label={t('mainConv.patrol.tag')}>
        <div className="wb-patrol-head">
          <span className="wb-patrol-tag">{t('mainConv.patrol.tag')}</span>
          {formatted.headline && formatted.headline !== t('mainConv.patrol.tag') && (
            <span className={`wb-patrol-headline is-${formatted.tone}`} data-testid="wb-patrol-headline">
              {formatted.headline}
            </span>
          )}
          {timeStr && <time className="wb-patrol-time" dateTime={event.createdAt}>{timeStr}</time>}
        </div>
        <div className={`wb-patrol-body${expanded ? ' is-expanded' : ''}`}>
          <EntityMarkdown
            text={formatted.summary}
            entityIndex={entityIndex}
            onOpenEntity={onOpenEntity}
            onOpenThread={onOpenThread}
            className="markdown wb-patrol-md"
          />
          {expanded && formatted.technicalDetail && (
            <div className="wb-patrol-tech" data-testid="wb-patrol-tech-detail">
              <span className="wb-patrol-tech-label">{t('mainConv.patrol.technicalDetail')}</span>
              <code className="wb-patrol-tech-code">{formatted.technicalDetail}</code>
            </div>
          )}
        </div>
        <button
          type="button"
          className="wb-patrol-toggle"
          data-testid="wb-patrol-toggle"
          aria-expanded={expanded}
          onClick={() => setExpanded((v) => !v)}
        >
          {expanded ? t('mainConv.patrol.collapse') : t('mainConv.patrol.expand')}
        </button>
      </aside>
    </div>
  );
}

export function TimelinePatrolRoutineRow({
  events,
  taskTitleById,
  entityIndex,
  onOpenEntity,
  onOpenThread,
}: {
  events: readonly StewardSupervisionEventRecord[];
  taskTitleById?: ReadonlyMap<string, string>;
  entityIndex?: EntityLinkIndex | null;
  onOpenEntity?: (target: EntityTarget) => void;
  onOpenThread?: (threadId: string) => void;
}) {
  const [open, setOpen] = useState(false);
  if (events.length === 0) return null;
  const lastAt = events[events.length - 1]?.createdAt ?? '';
  const timeStr = lastAt ? clockLabel(lastAt) : '';

  return (
    <div className="row timeline-patrol-routine-row" data-testid="timeline-patrol-routine">
      <div className="wb-patrol-routine">
        <button
          type="button"
          className="wb-patrol-routine-toggle"
          data-testid="wb-patrol-routine-toggle"
          aria-expanded={open}
          onClick={() => setOpen((v) => !v)}
        >
          <span className="wb-patrol-routine-quote" aria-hidden="true">&gt;</span>
          <span className="wb-patrol-routine-label">
            {events.length > 1
              ? t('mainConv.patrol.backgroundHandledCount', events.length)
              : t('mainConv.patrol.backgroundHandled')}
          </span>
          {timeStr && <time className="wb-patrol-routine-time" dateTime={lastAt}>{timeStr}</time>}
          <span className={`wb-patrol-routine-chev${open ? ' open' : ''}`} aria-hidden="true">
            <IconChevron size={12} open />
          </span>
        </button>
        {open && (
          <ul className="wb-patrol-routine-list" data-testid="wb-patrol-routine-list">
            {events.map((ev) => {
              const title = ev.taskId ? (taskTitleById?.get(ev.taskId) ?? null) : null;
              const formatted = formatPatrolEventDisplay(ev, title);
              const evTime = ev.createdAt ? clockLabel(ev.createdAt) : '';
              return (
                <li key={ev.id} className="wb-patrol-routine-item">
                  {evTime && <time className="wb-patrol-routine-item-time" dateTime={ev.createdAt}>{evTime}</time>}
                  <EntityMarkdown
                    text={formatted.summary}
                    entityIndex={entityIndex}
                    onOpenEntity={onOpenEntity}
                    onOpenThread={onOpenThread}
                    className="markdown wb-patrol-routine-md"
                  />
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </div>
  );
}

export function renderTimelineOverlayEntries(
  entries: readonly TimelineOverlayEntry[] | undefined,
  opts: {
    agents: readonly AgentInfo[];
    threadId?: string;
    modelsByAgent?: Record<string, ModelOption[]>;
    dispatchPresets?: DispatchPresetSettings;
    taskTitleById?: ReadonlyMap<string, string>;
    entityIndex?: EntityLinkIndex | null;
    onOpenChildThread: (threadId: string) => void;
    onOpenEntity?: (target: EntityTarget) => void;
    onOpenApprovals?: () => void;
    onNeedModels?: (agentId: string) => void;
    onConfirmPlan?: (payload: TimelinePlanCardSubmit) => Promise<void> | void;
    onCancelPlan?: (planId: string | null) => Promise<void> | void;
  },
) {
  if (!entries || entries.length === 0) return null;
  return entries.map((entry) => {
    if (entry.kind === 'plan') {
      return (
        <TimelinePlanCard
          key={entry.key}
          mode="approval"
          planId={entry.planId}
          initialTasks={entry.tasks}
          threadId={opts.threadId}
          agents={opts.agents}
          modelsByAgent={opts.modelsByAgent}
          settings={opts.dispatchPresets}
          createdAt={entry.at}
          onNeedModels={opts.onNeedModels}
          onConfirm={(payload) => opts.onConfirmPlan?.(payload)}
          onCancel={(pid) => opts.onCancelPlan?.(pid)}
        />
      );
    }
    if (entry.kind === 'dispatch') {
      return (
        <TimelineDispatchCard
          key={entry.key}
          item={entry.item}
          agents={opts.agents}
          onOpenThread={opts.onOpenChildThread}
          onOpenTaskDetail={opts.onOpenEntity ? (id) => opts.onOpenEntity!({ kind: 'task', id }) : undefined}
          onOpenApprovals={opts.onOpenApprovals}
        />
      );
    }
    if (entry.kind === 'patrol_substantive') {
      const taskTitle = entry.event.taskId ? (opts.taskTitleById?.get(entry.event.taskId) ?? null) : null;
      return (
        <TimelinePatrolCard
          key={entry.key}
          event={entry.event}
          taskTitle={taskTitle}
          entityIndex={opts.entityIndex}
          onOpenEntity={opts.onOpenEntity}
          onOpenThread={opts.onOpenChildThread}
        />
      );
    }
    return (
      <TimelinePatrolRoutineRow
        key={entry.key}
        events={entry.events}
        taskTitleById={opts.taskTitleById}
        entityIndex={opts.entityIndex}
        onOpenEntity={opts.onOpenEntity}
        onOpenThread={opts.onOpenChildThread}
      />
    );
  });
}
