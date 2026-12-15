import { useState } from 'react';
import type { AgentInfo, StewardInlineCard, StewardTaskRecord } from '../api';
import { t } from '../i18n';
import { cleanReadableSummary, type ClassifiedLoopTask } from '../loopx/supervision';
import { folderName } from '../paths';
import { AgentMark } from './icons';

const DEFAULT_VISIBLE_LIMIT = 3;

export interface LoopInlineTaskCardsProps {
  tasks: readonly ClassifiedLoopTask[];
  agents: readonly AgentInfo[];
  /** Tasks already surfaced by the anchored bottom decision card are omitted to prevent duplication. */
  excludeTaskIds?: ReadonlySet<string>;
  excludeThreadIds?: ReadonlySet<string>;
  /** Hide inline cards when the bottom "In progress" panel is open to prevent duplicate task lists. */
  hidden?: boolean;
  /** Maximum cards rendered before folding the remainder behind a toggle (default 3). */
  maxVisible?: number;
  onOpenThread: (threadId: string) => void;
  onOpenApprovals: () => void;
}

export function planTaskSummary(task: Extract<StewardInlineCard, { kind: 'plan_approval' }>['tasks'][number]): string {
  const execution = [task.agent, task.model, taskPermissionLabel(task), task.cwd].filter(Boolean).join(' · ');
  return [...new Set([task.title, task.objective, ...task.doneWhen, execution].filter(Boolean))].join('\n');
}

export function taskPermissionLabel(
  task: Partial<Pick<StewardTaskRecord, 'readonly' | 'permissionMode'>>,
): string | null {
  if (task.permissionMode === 'read_only' || task.readonly === true) {
    return t('mainConv.inlineTasks.readOnly');
  }
  if (task.permissionMode === 'ask') return t('mainConv.dock.permAsk');
  if (task.permissionMode === 'full_access') return t('mainConv.dock.permFullAccess');
  if (task.permissionMode === 'auto_edit' || task.readonly === false) {
    return t('mainConv.dock.permAutoEdit');
  }
  return null;
}

export function taskWorkspaceName(
  task: Partial<Pick<StewardTaskRecord, 'resolvedCwd' | 'sourceCwd' | 'workspaceResolved'>>,
): string | null {
  const raw =
    task.sourceCwd ||
    task.workspaceResolved?.worktree?.of ||
    task.resolvedCwd ||
    task.workspaceResolved?.path ||
    '';
  const trimmed = raw.replace(/\/+$/, '');
  if (!trimmed) return null;
  const name = folderName(trimmed);
  return name && name !== '/' ? name : null;
}

function taskCardSummary(task: Partial<StewardTaskRecord> & { title: string }): string | null {
  const normalizedTitle = task.title.replace(/\s+/g, ' ').trim();
  const progress = cleanReadableSummary(task.resultSummary || task.errorMessage || null);
  if (progress && progress !== normalizedTitle) return progress;
  const objective = cleanReadableSummary(task.objective);
  if (objective && objective !== normalizedTitle) return objective;
  return null;
}

function statusTextFor(item: ClassifiedLoopTask): string {
  return t(`mainConv.dock.status.${item.stateKey}`);
}

export function LoopInlineTaskCards({
  tasks,
  agents,
  excludeTaskIds,
  excludeThreadIds,
  hidden = false,
  maxVisible = DEFAULT_VISIBLE_LIMIT,
  onOpenThread,
  onOpenApprovals,
}: LoopInlineTaskCardsProps) {
  const [expanded, setExpanded] = useState(false);

  if (hidden) return null;

  const visible = tasks.filter((item) => {
    if (excludeTaskIds?.has(item.task.id)) return false;
    if (item.task.threadId && excludeThreadIds?.has(item.task.threadId)) return false;
    return true;
  });
  if (visible.length === 0) return null;

  const limit = Math.max(1, maxVisible);
  const hiddenCount = Math.max(0, visible.length - limit);
  const displayed = expanded || hiddenCount === 0 ? visible : visible.slice(0, limit);

  return (
    <section
      className="loop-inline-tasks"
      data-testid="loop-inline-tasks"
      aria-label={t('mainConv.inlineTasks.label')}
    >
      <div className="loop-inline-tasks-list">
        {displayed.map((item) => {
          const { task, stateKey, tone } = item;
          const agent = agents.find((a) => a.id === task.agent);
          const agentLabel = agent?.label ?? task.agent;
          const permLabel = taskPermissionLabel(task);
          const workspace = taskWorkspaceName(task);
          const summary = taskCardSummary(task);

          return (
            <button
              key={task.id}
              type="button"
              className={`loop-inline-task-card is-${tone}`}
              data-testid="loop-inline-task-card"
              data-task-id={task.id}
              data-child-thread-id={task.threadId ?? undefined}
              data-task-state={stateKey}
              onClick={() => {
                if (task.threadId) onOpenThread(task.threadId);
                else onOpenApprovals();
              }}
            >
              <span className="loop-inline-task-top">
                <span className="loop-inline-task-head-left">
                  <span className="loop-inline-task-dot-col" aria-hidden="true">
                    <span className={`loop-inline-dot is-${tone}`} />
                  </span>
                  <span className="loop-inline-task-title">{task.title}</span>
                </span>
                <span className="loop-inline-task-head-right">
                  <span className={`loop-inline-task-status is-${tone}`}>{statusTextFor(item)}</span>
                  <span className="loop-inline-task-arrow" aria-hidden="true">↗</span>
                </span>
              </span>

              <span className="loop-inline-task-meta">
                <span className="loop-inline-task-agent">
                  {agent?.icon && (
                    <span className="loop-inline-task-agent-icon" aria-hidden="true">
                      <AgentMark path={agent.icon} size={12} />
                    </span>
                  )}
                  <span>{agentLabel}</span>
                </span>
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

              {summary && (
                <span className="loop-inline-task-detail">{summary}</span>
              )}
            </button>
          );
        })}
      </div>

      {hiddenCount > 0 && (
        <button
          type="button"
          className="loop-inline-tasks-toggle"
          data-testid="loop-inline-tasks-toggle"
          aria-expanded={expanded}
          onClick={() => setExpanded((v) => !v)}
        >
          {expanded
            ? t('mainConv.inlineTasks.collapse')
            : t('mainConv.inlineTasks.showMore', hiddenCount)}
        </button>
      )}
    </section>
  );
}
