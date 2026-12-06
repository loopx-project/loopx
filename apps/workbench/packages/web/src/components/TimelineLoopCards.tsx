import { useMemo, useState } from 'react';
import {
  buildBuiltinDispatchPresets,
  EMPTY_DISPATCH_PRESET_SETTINGS,
  orderDispatchPresets,
  type DispatchPresetSettings,
} from '../../../daemon/src/dispatch-presets';
import type {
  AgentInfo,
  ModelOption,
  StewardSupervisionEventRecord,
  StewardTaskPermissionMode,
  StewardTaskRecord,
  StewardWorkspacePolicy,
} from '../api';
import { t } from '../i18n';
import type { EntityLinkIndex } from '../markdown-links';
import { cleanReadableSummary, type ClassifiedLoopTask } from '../loopx/supervision';
import type { TimelineOverlayEntry, TimelinePlanCardData } from '../loopx/timeline-stream';
import { EFFORT_LABELS } from '../permissions';
import { clockLabel } from '../timeline';
import { EntityMarkdown, type EntityTarget } from './EntityMarkdown';
import { taskPermissionLabel, taskWorkspaceName } from './LoopInlineTaskCards';
import { AgentMark, IconCheck, IconChevron, IconCube, IconFolder, IconList } from './icons';

export interface PlanTaskOverrideChoice {
  taskId: string;
  agent: string;
  model: string | null;
  effort: string | null;
  permissionMode: StewardTaskPermissionMode;
  workspacePolicy: StewardWorkspacePolicy;
  presetId: string | null;
}

export type PlanRememberScope = 'once' | 'thread' | 'global';

function planWorkspaceLabel(policy: StewardWorkspacePolicy | undefined): string {
  if (policy === 'existing') return t('planCard.workspaceExisting');
  if (policy === 'existing_queue') return t('planCard.workspaceQueue');
  return t('planCard.workspaceNew');
}

function planPermissionLabel(mode: StewardTaskPermissionMode | null | undefined): string {
  if (mode === 'read_only') return t('mainConv.dock.permReadOnly');
  if (mode === 'ask') return t('mainConv.dock.permAsk');
  if (mode === 'full_access') return t('mainConv.dock.permFullAccess');
  return t('mainConv.dock.permAutoEdit');
}

const ALL_PLAN_PERMISSIONS: readonly StewardTaskPermissionMode[] = ['auto_edit', 'ask', 'read_only', 'full_access'];

function supportedPlanPermissions(
  agentId: string,
  agents: readonly AgentInfo[],
): readonly StewardTaskPermissionMode[] {
  const agent = agents.find((a) => a.id === agentId);
  const raw = agent?.capabilities?.permissionModes as readonly string[] | undefined;
  if (!raw) return ALL_PLAN_PERMISSIONS;
  if (raw.length === 0) return ['auto_edit'];
  const filtered = ALL_PLAN_PERMISSIONS.filter((mode) =>
    mode === 'read_only'
      ? raw.includes('read_only') || raw.includes('ask')
      : raw.includes(mode),
  );
  return filtered.length > 0 ? filtered : ['auto_edit'];
}

function normalizePlanPermission(
  agentId: string,
  requested: StewardTaskPermissionMode,
  agents: readonly AgentInfo[],
): StewardTaskPermissionMode {
  const supported = supportedPlanPermissions(agentId, agents);
  if (supported.includes(requested)) return requested;
  return supported.includes('auto_edit') ? 'auto_edit' : supported[0]!;
}

export function TimelinePlanCard({
  plan,
  threadId,
  agents,
  modelsByAgent = {},
  dispatchPresets = EMPTY_DISPATCH_PRESET_SETTINGS,
  onApprovePlan,
  onRejectPlan,
}: {
  plan: TimelinePlanCardData;
  threadId?: string | null;
  agents: readonly AgentInfo[];
  modelsByAgent?: Record<string, ModelOption[]>;
  dispatchPresets?: DispatchPresetSettings;
  onApprovePlan?: (
    planId: string,
    overrides: PlanTaskOverrideChoice[],
    remember: PlanRememberScope,
  ) => Promise<void> | void;
  onRejectPlan?: (planId: string) => Promise<void> | void;
}) {
  const availableAgents = useMemo(() => agents.filter((a) => !a.hidden && a.available), [agents]);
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
      orderDispatchPresets(dispatchPresets.customPresets, builtinPresets, {
        threadDefaultPresetId: threadId ? (dispatchPresets.threadDefaults[threadId] ?? null) : null,
        globalDefaultPresetId: dispatchPresets.globalDefaultPresetId ?? null,
        availableAgentIds,
      }),
    [dispatchPresets, builtinPresets, threadId, availableAgentIds],
  );

  const [editsByTaskId, setEditsByTaskId] = useState<Record<string, PlanTaskOverrideChoice>>({});
  const [openEditor, setOpenEditor] = useState<{ taskId: string; kind: 'preset' | 'env' } | null>(null);
  const [remember, setRemember] = useState<PlanRememberScope>('once');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const resolveTaskChoice = (task: TimelinePlanCardData['tasks'][number]): PlanTaskOverrideChoice => {
    const edited = editsByTaskId[task.taskId];
    if (edited) return edited;
    return {
      taskId: task.taskId,
      agent: task.agent,
      model: task.model ?? null,
      effort: task.effort ?? null,
      permissionMode: task.permissionMode ?? 'auto_edit',
      workspacePolicy: task.workspacePolicy ?? 'new',
      presetId: null,
    };
  };

  const updateTaskChoice = (task: TimelinePlanCardData['tasks'][number], patch: Partial<PlanTaskOverrideChoice>) => {
    const base = resolveTaskChoice(task);
    setEditsByTaskId((prev) => ({
      ...prev,
      [task.taskId]: { ...base, ...patch },
    }));
  };

  const handleStart = async () => {
    if (!onApprovePlan || busy) return;
    setBusy(true);
    setError(null);
    setOpenEditor(null);
    try {
      const overrides = plan.tasks.map((task) => resolveTaskChoice(task));
      await onApprovePlan(plan.planId, overrides, remember);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const handleDismiss = async () => {
    if (!onRejectPlan || busy) return;
    setBusy(true);
    setError(null);
    setOpenEditor(null);
    try {
      await onRejectPlan(plan.planId);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const isSaved = remember === 'thread' || remember === 'global';

  return (
    <div className="row timeline-plan-row" data-testid="timeline-plan-card" data-plan-id={plan.planId}>
      <section className="wb-plan-card" aria-label={t('planCard.header', plan.tasks.length)}>
        <header className="wb-plan-head">
          <span className="wb-plan-head-l">
            <IconList size={13} />
            <span>{t('planCard.header', plan.tasks.length)}</span>
          </span>
          <span className="wb-plan-head-r">{t('planCard.editChipHint')}</span>
        </header>

        <div className="wb-plan-tasks">
          {plan.tasks.map((task, idx) => {
            const choice = resolveTaskChoice(task);
            const agentInfo = agents.find((a) => a.id === choice.agent);
            const agentLabel = agentInfo?.label ?? choice.agent;
            const effortLabel = choice.effort ? (EFFORT_LABELS[choice.effort] ?? choice.effort) : null;
            const presetSummary = [agentLabel, choice.model, effortLabel].filter(Boolean).join(' · ');
            const envSummary = `${planWorkspaceLabel(choice.workspacePolicy)} · ${planPermissionLabel(choice.permissionMode)}`;
            const presetOpen = openEditor?.taskId === task.taskId && openEditor.kind === 'preset';
            const envOpen = openEditor?.taskId === task.taskId && openEditor.kind === 'env';

            return (
              <div key={task.taskId} className="wb-plan-task" data-testid="timeline-plan-task" data-task-id={task.taskId}>
                <div className="wb-plan-task-title">
                  <span className="wb-plan-idx" aria-hidden="true">{idx + 1}</span>
                  <span>{task.title}</span>
                </div>
                <div className="wb-plan-chips">
                  <button
                    type="button"
                    className={`wb-plan-chip is-preset${presetOpen ? ' is-open' : ''}`}
                    data-testid="plan-chip-preset"
                    disabled={busy}
                    onClick={() => setOpenEditor(presetOpen ? null : { taskId: task.taskId, kind: 'preset' })}
                  >
                    {agentInfo?.icon ? <AgentMark path={agentInfo.icon} size={12} /> : <IconCube size={12} />}
                    <span className="wb-plan-chip-text">{presetSummary}</span>
                    <IconChevron size={11} open />
                  </button>
                  <button
                    type="button"
                    className={`wb-plan-chip${envOpen ? ' is-open' : ''}`}
                    data-testid="plan-chip-env"
                    disabled={busy}
                    onClick={() => setOpenEditor(envOpen ? null : { taskId: task.taskId, kind: 'env' })}
                  >
                    <IconFolder size={12} />
                    <span className="wb-plan-chip-text">{envSummary}</span>
                    <IconChevron size={11} open />
                  </button>
                </div>

                {presetOpen && (
                  <div className="wb-plan-inline-editor" data-testid="plan-preset-editor">
                    <div className="wb-plan-ie-head">
                      <span>{t('planCard.choosePreset')}</span>
                      <button type="button" className="wb-plan-ie-close" onClick={() => setOpenEditor(null)}>
                        {t('planCard.collapse')}
                      </button>
                    </div>
                    <div className="wb-plan-ie-list">
                      {orderedPresets.map(({ preset }) => {
                        const presetAgent = agents.find((a) => a.id === preset.agent);
                        const selected =
                          choice.presetId === preset.id ||
                          (!choice.presetId &&
                            choice.agent === preset.agent &&
                            (choice.model ?? null) === (preset.model ?? null) &&
                            (choice.effort ?? null) === (preset.effort ?? null));
                        const presetEffort = preset.effort ? (EFFORT_LABELS[preset.effort] ?? preset.effort) : null;
                        const detail = [presetAgent?.label ?? preset.agent, preset.model, presetEffort].filter(Boolean).join(' · ');
                        return (
                          <button
                            key={preset.id}
                            type="button"
                            className={`wb-plan-ie-opt${selected ? ' is-selected' : ''}`}
                            data-testid="plan-preset-option"
                            data-preset-id={preset.id}
                            onClick={() => {
                              updateTaskChoice(task, {
                                presetId: preset.id,
                                agent: preset.agent,
                                model: preset.model,
                                effort: preset.effort,
                                permissionMode: normalizePlanPermission(preset.agent, preset.permissionMode, agents),
                              });
                              setOpenEditor(null);
                            }}
                          >
                            <span className="wb-plan-ie-opt-main">
                              <strong>{preset.name}</strong>
                              <small>{detail}</small>
                            </span>
                            {selected && <IconCheck size={13} />}
                          </button>
                        );
                      })}
                    </div>
                  </div>
                )}

                {envOpen && (
                  <div className="wb-plan-inline-editor" data-testid="plan-env-editor">
                    <div className="wb-plan-ie-head">
                      <span>{t('planCard.chooseEnv')}</span>
                      <button type="button" className="wb-plan-ie-close" onClick={() => setOpenEditor(null)}>
                        {t('planCard.collapse')}
                      </button>
                    </div>
                    <div className="wb-plan-ie-pills-group">
                      <span className="wb-plan-ie-label">{t('planCard.workspace')}</span>
                      <div className="wb-plan-ie-pills">
                        {(['new', 'existing', 'existing_queue'] as const).map((ws) => (
                          <button
                            key={ws}
                            type="button"
                            className={`wb-plan-ie-pill${choice.workspacePolicy === ws ? ' is-active' : ''}`}
                            onClick={() => updateTaskChoice(task, { workspacePolicy: ws })}
                          >
                            {planWorkspaceLabel(ws)}
                          </button>
                        ))}
                      </div>
                    </div>
                    <div className="wb-plan-ie-pills-group">
                      <span className="wb-plan-ie-label">{t('entity.drawer.permission')}</span>
                      <div className="wb-plan-ie-pills">
                        {supportedPlanPermissions(choice.agent, agents).map((perm) => (
                          <button
                            key={perm}
                            type="button"
                            className={`wb-plan-ie-pill${choice.permissionMode === perm ? ' is-active' : ''}`}
                            onClick={() => updateTaskChoice(task, { permissionMode: perm })}
                          >
                            {planPermissionLabel(perm)}
                          </button>
                        ))}
                      </div>
                    </div>
                  </div>
                )}
              </div>
            );
          })}
        </div>

        <div className="wb-plan-rem-row">
          <button
            type="button"
            role="checkbox"
            aria-checked={isSaved}
            className={`wb-rem-dot-btn${isSaved ? ' is-on' : ''}`}
            data-testid="plan-card-remember-dot"
            disabled={busy}
            onClick={() => setRemember((cur) => (cur === 'once' ? 'thread' : 'once'))}
          >
            <span className="wb-rem-dot" aria-hidden="true">
              {isSaved && <IconCheck size={9} />}
            </span>
            <span>
              {remember === 'global'
                ? t('dispatchPreset.saveGlobalDefault')
                : t('dispatchPreset.saveDefault')}
            </span>
          </button>
          {remember === 'thread' && (
            <button
              type="button"
              className="wb-rem-upgrade-btn"
              data-testid="plan-card-upgrade-global"
              disabled={busy}
              onClick={() => setRemember('global')}
            >
              {t('dispatchPreset.upgradeToGlobal')}
            </button>
          )}
        </div>

        {error && (
          <p className="wb-plan-error" role="alert">
            {error}
          </p>
        )}

        <footer className="wb-plan-actions">
          <button
            type="button"
            className="wb-plan-btn is-ghost"
            data-testid="plan-card-dismiss"
            disabled={busy || !onRejectPlan}
            onClick={() => void handleDismiss()}
          >
            {t('planCard.dismiss')}
          </button>
          <button
            type="button"
            className="wb-plan-btn is-primary"
            data-testid="plan-card-start"
            disabled={busy || !onApprovePlan}
            onClick={() => void handleStart()}
          >
            {busy ? t('planCard.starting') : t('planCard.start', plan.tasks.length)}
          </button>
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
  entityIndex,
  onOpenEntity,
  onOpenThread,
}: {
  event: StewardSupervisionEventRecord;
  entityIndex?: EntityLinkIndex | null;
  onOpenEntity?: (target: EntityTarget) => void;
  onOpenThread?: (threadId: string) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const text = cleanReadableSummary(event.detail) || event.detail.trim();
  if (!text) return null;
  const timeStr = event.createdAt ? clockLabel(event.createdAt) : '';

  return (
    <div className="row timeline-patrol-row" data-testid="timeline-patrol-card" data-patrol-id={event.id}>
      <aside className="wb-patrol-card is-inline" data-testid="wb-patrol-card" aria-label={t('mainConv.patrol.tag')}>
        <div className="wb-patrol-head">
          <span className="wb-patrol-tag">{t('mainConv.patrol.tag')}</span>
          {timeStr && <time className="wb-patrol-time" dateTime={event.createdAt}>{timeStr}</time>}
        </div>
        <div className={`wb-patrol-body${expanded ? ' is-expanded' : ''}`}>
          <EntityMarkdown
            text={text}
            entityIndex={entityIndex}
            onOpenEntity={onOpenEntity}
            onOpenThread={onOpenThread}
            className="markdown wb-patrol-md"
          />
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
  entityIndex,
  onOpenEntity,
  onOpenThread,
}: {
  events: readonly StewardSupervisionEventRecord[];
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
              const line = cleanReadableSummary(ev.detail) || ev.detail.trim();
              const evTime = ev.createdAt ? clockLabel(ev.createdAt) : '';
              return (
                <li key={ev.id} className="wb-patrol-routine-item">
                  {evTime && <time className="wb-patrol-routine-item-time" dateTime={ev.createdAt}>{evTime}</time>}
                  <EntityMarkdown
                    text={line}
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
    threadId?: string | null;
    modelsByAgent?: Record<string, ModelOption[]>;
    dispatchPresets?: DispatchPresetSettings;
    entityIndex?: EntityLinkIndex | null;
    onOpenChildThread: (threadId: string) => void;
    onOpenEntity?: (target: EntityTarget) => void;
    onOpenApprovals?: () => void;
    onApprovePlan?: (
      planId: string,
      overrides: PlanTaskOverrideChoice[],
      remember: PlanRememberScope,
    ) => Promise<void> | void;
    onRejectPlan?: (planId: string) => Promise<void> | void;
  },
) {
  if (!entries || entries.length === 0) return null;
  return entries.map((entry) => {
    if (entry.kind === 'plan_approval') {
      return (
        <TimelinePlanCard
          key={entry.key}
          plan={entry.plan}
          threadId={opts.threadId}
          agents={opts.agents}
          modelsByAgent={opts.modelsByAgent}
          dispatchPresets={opts.dispatchPresets}
          onApprovePlan={opts.onApprovePlan}
          onRejectPlan={opts.onRejectPlan}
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
      return (
        <TimelinePatrolCard
          key={entry.key}
          event={entry.event}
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
        entityIndex={opts.entityIndex}
        onOpenEntity={opts.onOpenEntity}
        onOpenThread={opts.onOpenChildThread}
      />
    );
  });
}
