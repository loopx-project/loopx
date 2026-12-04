import type { AgentInfo } from '../api';
import { t } from '../i18n';
import { timeAgo } from '../sessions';
import { cleanReadableSummary, type ClassifiedLoopTask } from '../loopx/supervision';

export interface LoopInlineTaskCardsProps {
  tasks: readonly ClassifiedLoopTask[];
  agents: readonly AgentInfo[];
  onOpenThread: (threadId: string) => void;
  onOpenApprovals: () => void;
}

function statusTextFor(item: ClassifiedLoopTask): string {
  return t(`mainConv.dock.status.${item.stateKey}`);
}

export function LoopInlineTaskCards({
  tasks,
  agents,
  onOpenThread,
  onOpenApprovals,
}: LoopInlineTaskCardsProps) {
  if (tasks.length === 0) return null;
  const agentLabelMap = new Map(agents.map((a) => [a.id, a.label]));
  const now = Date.now();

  return (
    <section
      className="loop-inline-tasks"
      data-testid="loop-inline-tasks"
      aria-label={t('mainConv.inlineTasks.label')}
    >
      {tasks.map((item) => {
        const { task, stateKey, tone, activeGrant } = item;
        const agentLabel = agentLabelMap.get(task.agent) ?? task.agent;
        const rawDetail =
          stateKey === 'failed' || stateKey === 'cancelled'
            ? task.errorMessage
            : task.resultSummary;
        const detail = cleanReadableSummary(rawDetail);
        const canOpenThread = Boolean(task.threadId);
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
            <span className="loop-inline-task-branch" aria-hidden="true">↳</span>
            <span className="loop-inline-task-body">
              <span className="loop-inline-task-head">
                <span className="loop-inline-task-title">{task.title}</span>
                <span className="loop-inline-task-chips">
                  <span className="loop-inline-task-chip">{agentLabel}</span>
                  {task.readonly && (
                    <span className="loop-inline-task-chip is-muted">{t('mainConv.inlineTasks.readOnly')}</span>
                  )}
                  {activeGrant && (
                    <span className="loop-inline-task-chip is-supervised">{t('mainConv.inlineTasks.supervised')}</span>
                  )}
                </span>
              </span>
              <span className="loop-inline-task-meta">
                <time dateTime={task.updatedAt}>{timeAgo(task.updatedAt, now)}</time>
                <span aria-hidden="true">·</span>
                <span className={`loop-inline-task-status is-${tone}`}>
                  {tone === 'error' ? (
                    <span className="loop-inline-task-alert-mark" aria-hidden="true">!</span>
                  ) : (
                    <span className="loop-inline-task-dot" aria-hidden="true" />
                  )}
                  <span>{statusTextFor(item)}</span>
                </span>
                {detail && <span className="loop-inline-task-detail">· {detail}</span>}
              </span>
            </span>
            <span className="loop-inline-task-arrow" aria-hidden="true">
              {canOpenThread ? '↗' : '›'}
            </span>
          </button>
        );
      })}
    </section>
  );
}
