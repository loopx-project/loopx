import { useMemo, useState } from 'react';
import {
  buildBuiltinDispatchPresets,
  builtinPresetId,
  EMPTY_DISPATCH_PRESET_SETTINGS,
  normalizeDispatchPermissionForAgent,
  orderDispatchPresets,
  supportedDispatchPermissionModes,
  type DispatchPreset,
  type DispatchPresetSettings,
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
import { AgentMark, IconCheck, IconChevron, IconClose, IconPlus } from './icons';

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

function formatPresetChipLabel(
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

const EMPTY_MODELS: Record<string, ModelOption[]> = {};

/**
 * In-timeline Dispatch Plan Card: renders either a persisted `awaiting_approval` backend plan
 * or a user-initiated manual dispatch draft plan directly in the conversation stream.
 * Each task row supports inline preset chip switching (`Agent · model · effort`) and
 * permission/workspace switching, with remember policy + Start/Cancel actions.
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
          model: task.model ?? null,
          effort: task.effort ?? null,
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
  const [openEditor, setOpenEditor] = useState<{ idx: number; kind: 'preset' | 'env' } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const updateRow = (idx: number, patch: Partial<PlanCardTaskDraft>) => {
    setRows((prev) => prev.map((row, i) => (i === idx ? { ...row, ...patch } : row)));
  };

  const applyPreset = (idx: number, preset: DispatchPreset) => {
    const normalizedPerm = normalizePerm(preset.permissionMode, preset.agent);
    const currentWorkspace = rows[idx]?.workspace ?? 'new';
    const nextWorkspace: PlanCardTaskDraft['workspace'] =
      normalizedPerm === 'read_only'
        ? 'readonly'
        : currentWorkspace === 'readonly'
          ? 'new'
          : currentWorkspace;
    updateRow(idx, {
      presetId: preset.id,
      agent: preset.agent,
      model: preset.model,
      effort: preset.effort,
      permissionMode: normalizedPerm,
      workspace: nextWorkspace,
    });
    setOpenEditor(null);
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
    setOpenEditor((cur) => (cur?.idx === idx ? null : cur));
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

  return (
    <div
      className="row timeline-plan-row"
      data-testid="timeline-plan-card"
      data-plan-mode={mode}
      data-plan-id={planId ?? undefined}
    >
      <section className="timeline-plan-card" aria-label={t('planCard.title')}>
        <header className="timeline-plan-head">
          <div className="timeline-plan-head-left">
            <span className="timeline-plan-title">{t('planCard.title')}</span>
            <span className="timeline-plan-badge">{t('planCard.taskCount', rows.length)}</span>
            {timeStr && <time className="timeline-plan-time" dateTime={createdAt}>{timeStr}</time>}
          </div>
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
        </header>

        <div className="timeline-plan-list">
          {rows.map((row, idx) => {
            const agentInfo = agents.find((a) => a.id === row.agent);
            const presetOpen = openEditor?.idx === idx && openEditor.kind === 'preset';
            const envOpen = openEditor?.idx === idx && openEditor.kind === 'env';
            const presetText = formatPresetChipLabel(row, agents, modelsByAgent);
            const envText = `${workspaceChipLabel(row.workspace)} · ${permissionChipLabel(row.permissionMode)}`;

            return (
              <div key={row.id} className="timeline-plan-task" data-testid="plan-card-task" data-task-index={idx}>
                <div className="timeline-plan-task-top">
                  <span className="timeline-plan-num" aria-hidden="true">{idx + 1}</span>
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
                  {mode === 'draft' && rows.length > 1 && (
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
                    className={`timeline-plan-chip is-preset${presetOpen ? ' is-open' : ''}`}
                    data-testid="plan-card-preset-chip"
                    aria-expanded={presetOpen}
                    disabled={busy}
                    onClick={() => setOpenEditor(presetOpen ? null : { idx, kind: 'preset' })}
                  >
                    {agentInfo?.icon && <AgentMark path={agentInfo.icon} size={12} />}
                    <span className="timeline-plan-chip-text">{presetText || t('planCard.presetPlaceholder')}</span>
                    <IconChevron size={11} open={presetOpen} />
                  </button>

                  <button
                    type="button"
                    className={`timeline-plan-chip${envOpen ? ' is-open' : ''}`}
                    data-testid="plan-card-env-chip"
                    aria-expanded={envOpen}
                    disabled={busy}
                    onClick={() => setOpenEditor(envOpen ? null : { idx, kind: 'env' })}
                  >
                    <span className="timeline-plan-chip-text">{envText}</span>
                    <IconChevron size={11} open={envOpen} />
                  </button>
                </div>

                {presetOpen && (
                  <div className="timeline-plan-chooser" data-testid="plan-card-preset-chooser" role="listbox" aria-label={t('planCard.choosePreset')}>
                    {orderedPresets.map((entry) => {
                      const selected =
                        entry.preset.id === row.presetId ||
                        (row.presetId === null &&
                          entry.preset.agent === row.agent &&
                          (entry.preset.model ?? null) === (row.model ?? null) &&
                          (entry.preset.effort ?? null) === (row.effort ?? null));
                      const pAgent = agents.find((a) => a.id === entry.preset.agent);
                      const pLabel = formatPresetChipLabel(entry.preset, agents, modelsByAgent);
                      return (
                        <button
                          key={entry.preset.id}
                          type="button"
                          role="option"
                          aria-selected={selected}
                          className={`timeline-plan-opt${selected ? ' is-selected' : ''}`}
                          data-testid="plan-card-preset-option"
                          data-preset-id={entry.preset.id}
                          onClick={() => applyPreset(idx, entry.preset)}
                        >
                          <span className="timeline-plan-opt-main">
                            {pAgent?.icon && <AgentMark path={pAgent.icon} size={13} />}
                            <span className="timeline-plan-opt-name">{entry.preset.name}</span>
                            <span className="timeline-plan-opt-sub">{pLabel}</span>
                          </span>
                          {selected && <IconCheck size={13} />}
                        </button>
                      );
                    })}
                  </div>
                )}

                {envOpen && (() => {
                  const supportedPerms = supportedDispatchPermissionModes(agentInfo);
                  const supportsReadOnly = supportedPerms.includes('read_only');
                  const workspaceOptions: ReadonlyArray<'new' | 'shared' | 'readonly'> = supportsReadOnly
                    ? ['new', 'shared', 'readonly']
                    : ['new', 'shared'];
                  return (
                    <div className="timeline-plan-chooser is-env" data-testid="plan-card-env-chooser">
                      <div className="timeline-plan-env-group">
                        <span className="timeline-plan-env-label">{t('planCard.workspaceLabel')}</span>
                        <div className="timeline-plan-env-pills">
                          {workspaceOptions.map((ws) => (
                            <button
                              key={ws}
                              type="button"
                              className={`timeline-plan-mini-pill${row.workspace === ws ? ' is-active' : ''}`}
                              data-testid={`plan-card-ws-${ws}`}
                              onClick={() =>
                                updateRow(idx, {
                                  workspace: ws,
                                  ...(ws === 'readonly'
                                    ? { permissionMode: 'read_only' }
                                    : row.permissionMode === 'read_only'
                                      ? { permissionMode: normalizePerm('auto_edit', row.agent) }
                                      : {}),
                                })
                              }
                            >
                              {workspaceChipLabel(ws)}
                            </button>
                          ))}
                        </div>
                      </div>
                      <div className="timeline-plan-env-group">
                        <span className="timeline-plan-env-label">{t('planCard.permissionLabel')}</span>
                        <div className="timeline-plan-env-pills">
                          {supportedPerms.map((perm) => (
                            <button
                              key={perm}
                              type="button"
                              className={`timeline-plan-mini-pill${row.permissionMode === perm ? ' is-active' : ''}`}
                              data-testid={`plan-card-perm-${perm}`}
                              onClick={() =>
                                updateRow(idx, {
                                  permissionMode: perm,
                                  workspace: perm === 'read_only' ? 'readonly' : row.workspace === 'readonly' ? 'new' : row.workspace,
                                })
                              }
                            >
                              {permissionChipLabel(perm)}
                            </button>
                          ))}
                        </div>
                      </div>
                    </div>
                  );
                })()}
              </div>
            );
          })}
        </div>

        {error && (
          <p className="timeline-plan-error" role="alert" data-testid="plan-card-error">
            {error}
          </p>
        )}

        <footer className={`timeline-plan-foot${hasWritableTask ? '' : ' is-actions-only'}`}>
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

          <div className="timeline-plan-actions">
            <button
              type="button"
              className="ghost timeline-plan-cancel"
              data-testid="plan-card-cancel"
              disabled={busy}
              onClick={() => void handleCancel()}
            >
              {t('common.cancel')}
            </button>
            <button
              type="button"
              className="primary timeline-plan-start"
              data-testid="plan-card-start"
              disabled={busy}
              onClick={() => void handleConfirm()}
            >
              {busy ? t('planCard.starting') : t('planCard.startDispatch', activeCount)}
            </button>
          </div>
        </footer>
      </section>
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
