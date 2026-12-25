/**
 * Pure planner for the Loop page proactive User Todo dock and one-click auto-supervise flow.
 * Relies strictly on typed Core fields (`taskClass`, `decisionScope`, dependency links) — never prose/regex scraping.
 */
import { tFor, type Locale } from '../i18n';
import type { GoalTasks, Task } from './tasks';

export type UserTodoLane = 'hard_gate_hold' | 'agent_supervise';

export const HARD_GATE_DECISION_SCOPE_KINDS: ReadonlySet<string> = new Set([
  'production',
  'public_claim',
  'private_read',
]);

export interface GoalSupervisionItem {
  task: Task;
  lane: UserTodoLane;
  blocking: boolean;
}

export interface GoalSupervisionPlan {
  openCount: number;
  listedOpenCount: number;
  hiddenOpenCount: number;
  blockingCount: number;
  items: GoalSupervisionItem[];
  autoEligible: GoalSupervisionItem[];
  hardGateHold: GoalSupervisionItem[];
  summaryTodo: GoalSupervisionItem | null;
}

const TODO_DONE_PREFIX = 'todo_done:';

function priorityRank(priority: string | null | undefined): number {
  switch (priority) {
    case 'P0': return 0;
    case 'P1': return 1;
    case 'P2': return 2;
    case 'P3': return 3;
    case 'P4': return 4;
    default: return 5;
  }
}

export function isBlockingDownstream(task: Task, agentTasks: readonly Task[]): boolean {
  if (task.taskClass === 'user_gate') return true;
  if (task.blocks.length > 0) return true;
  const resumeToken = `${TODO_DONE_PREFIX}${task.id}`;
  return agentTasks.some(agentTask => {
    if (agentTask.state === 'done' || agentTask.archived) return false;
    return agentTask.blockedBy.includes(task.id)
      || agentTask.dependsOn.includes(task.id)
      || agentTask.resumeWhen?.trim() === resumeToken;
  });
}

export function classifyUserTodoLane(task: Task): UserTodoLane {
  if (task.taskClass === 'user_gate') return 'hard_gate_hold';
  const scopeKind = task.decisionScope?.kind?.trim().toLowerCase();
  if (scopeKind && HARD_GATE_DECISION_SCOPE_KINDS.has(scopeKind)) return 'hard_gate_hold';
  return 'agent_supervise';
}

export function buildGoalSupervisionPlan(
  tasks: GoalTasks | null,
  fallbackOpenCount = 0,
): GoalSupervisionPlan {
  if (tasks === null) {
    const safeFallback = Number.isFinite(fallbackOpenCount) ? Math.max(0, Math.floor(fallbackOpenCount)) : 0;
    return {
      openCount: safeFallback,
      listedOpenCount: 0,
      hiddenOpenCount: safeFallback,
      blockingCount: 0,
      items: [],
      autoEligible: [],
      hardGateHold: [],
      summaryTodo: null,
    };
  }

  const openUserTasks = tasks.user.tasks.filter(task => task.state !== 'done' && !task.archived);
  const ranked = openUserTasks.map((task, index) => ({
    index,
    item: {
      task,
      lane: classifyUserTodoLane(task),
      blocking: isBlockingDownstream(task, tasks.agent.tasks),
    } satisfies GoalSupervisionItem,
  }));

  ranked.sort((a, b) => {
    if (a.item.blocking !== b.item.blocking) return a.item.blocking ? -1 : 1;
    const rankDiff = priorityRank(a.item.task.priority) - priorityRank(b.item.task.priority);
    if (rankDiff !== 0) return rankDiff;
    return a.index - b.index;
  });

  const items = ranked.map(entry => entry.item);
  const listedOpenCount = items.length;
  const hiddenOpenCount = Math.max(0, tasks.user.hiddenOpen);
  const openCount = listedOpenCount + hiddenOpenCount;
  const autoEligible = items.filter(item => item.lane === 'agent_supervise');
  const hardGateHold = items.filter(item => item.lane === 'hard_gate_hold');

  return {
    openCount,
    listedOpenCount,
    hiddenOpenCount,
    blockingCount: items.filter(item => item.blocking).length,
    items,
    autoEligible,
    hardGateHold,
    summaryTodo: items[0] ?? null,
  };
}

function compactTitle(title: string): string {
  return title.replace(/\s+/g, ' ').trim();
}

export function buildAutoSuperviseInstruction(
  plan: GoalSupervisionPlan,
  loc: Locale = 'zh',
): string {
  if (plan.autoEligible.length === 0) return '';
  const todoLines = plan.autoEligible.map(({ task }) => `- \`${task.id}\`: ${compactTitle(task.title)}`).join('\n');
  const hiddenNote = plan.hiddenOpenCount > 0
    ? tFor(loc, 'loopx.todoDock.promptHiddenNote', plan.hiddenOpenCount)
    : '';
  return tFor(loc, 'loopx.todoDock.promptBody', todoLines) + hiddenNote;
}
