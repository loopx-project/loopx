import type { AgentInfo } from '../api';
import { t } from '../i18n';
import type { ClassifiedLoopTask } from '../loopx/supervision';

export interface LoopInlineTaskCardsProps {
  tasks: readonly ClassifiedLoopTask[];
  agents: readonly AgentInfo[];
  /** Tasks already surfaced by the anchored bottom decision card are omitted to prevent duplication. */
  excludeTaskIds?: ReadonlySet<string>;
  excludeThreadIds?: ReadonlySet<string>;
  onOpenThread: (threadId: string) => void;
  onOpenApprovals: () => void;
}

function statusTextFor(item: ClassifiedLoopTask): string {
  return t(`mainConv.dock.status.${item.stateKey}`);
}

export function LoopInlineTaskCards({
  tasks,
  excludeTaskIds,
  excludeThreadIds,
  onOpenThread,
  onOpenApprovals,
}: LoopInlineTaskCardsProps) {
  const visible = tasks.filter((item) => {
    if (excludeTaskIds?.has(item.task.id)) return false;
    if (item.task.threadId && excludeThreadIds?.has(item.task.threadId)) return false;
    return true;
  });
  if (visible.length === 0) return null;

  return (
    <section
      className="loop-inline-tasks"
      data-testid="loop-inline-tasks"
      aria-label={t('mainConv.inlineTasks.label')}
    >
      {visible.map((item) => {
        const { task, stateKey, tone } = item;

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
            <span className="loop-inline-task-dot-col" aria-hidden="true">
              <span className={`loop-inline-dot is-${tone}`} />
            </span>
            <span className="loop-inline-task-title">{task.title}</span>
            <span className="loop-inline-task-sep" aria-hidden="true">·</span>
            <span className={`loop-inline-task-status is-${tone}`}>{statusTextFor(item)}</span>
            <span className="loop-inline-task-arrow" aria-hidden="true">›</span>
          </button>
        );
      })}
    </section>
  );
}
