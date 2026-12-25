/**
 * Pure planner for the Loop page proactive User Todo dock and one-click auto-supervise flow.
 * Mirrors Core TypeScript authority (`loopx/control_plane/todos/supervise_plan.ts`) strictly
 * from typed fields (`taskClass`, `actionKind`, `decisionScope`, `superviseRecommendation`,
 * dependency links) with fail-closed classification — never prose/title/regex scraping.
 */
import { tFor, type Locale } from '../i18n';
import type { GoalTasks, Task } from './tasks';

export type UserTodoLane = 'direct_typed_resolve' | 'agent_supervise' | 'hard_gate_hold';

/**
 * Explicitly reversible decision_scope kinds eligible for auto-supervision.
 * Everything else (production, public_claim, private_read, write_scope, resource, other,
 * unknown/future kinds, or malformed decision_scope payloads) fails closed to `hard_gate_hold`.
 */
export const AUTO_SUPERVISE_ALLOWED_DECISION_SCOPE_KINDS: ReadonlySet<string> = new Set([
  'direction',
]);

/**
 * Mirrors Core `USER_GATE_ACTION_KIND_HINTS` in `loopx/control_plane/todos/user_gate.py`.
 * Used strictly on the typed `actionKind` field when `taskClass` is absent.
 */
export const USER_GATE_ACTION_KIND_HINTS: readonly string[] = [
  'approval',
  'approve',
  'boundary',
  'gate',
  'blocker',
  'credential',
  'private',
  'production',
  'leaderboard',
  'submission',
  'public_claim',
];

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
  directResolve: GoalSupervisionItem[];
  agentSupervise: GoalSupervisionItem[];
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

export function isNormalizedUserGateClass(taskClass: string | null | undefined): boolean {
  return taskClass?.trim().toLowerCase() === 'user_gate';
}

export function isBlockingDownstream(task: Task, agentTasks: readonly Task[]): boolean {
  if (task.state === 'done' || task.archived) return false;
  if (isNormalizedUserGateClass(task.taskClass)) return true;

  const agentById = new Map(agentTasks.map(agentTask => [agentTask.id, agentTask]));
  if (task.blocks.some(targetId => {
    const target = agentById.get(targetId);
    return !target || (target.state !== 'done' && !target.archived);
  })) {
    return true;
  }

  const resumeToken = `${TODO_DONE_PREFIX}${task.id}`;
  return agentTasks.some(agentTask => {
    if (agentTask.state === 'done' || agentTask.archived) return false;
    return agentTask.blockedBy.includes(task.id)
      || agentTask.dependsOn.includes(task.id)
      || agentTask.resumeWhen?.trim() === resumeToken;
  });
}

export function classifyUserTodoLane(task: Task): UserTodoLane {
  const normalizedClass = task.taskClass?.trim().toLowerCase() ?? '';
  if (normalizedClass === 'user_gate') return 'hard_gate_hold';

  // Fail closed on malformed or non-allowlisted decision_scope values even if task_class is user_action.
  if (task.decisionScopeMalformed) return 'hard_gate_hold';
  if (task.decisionScope) {
    const scopeKind = task.decisionScope.kind?.trim().toLowerCase() ?? '';
    if (!scopeKind || !AUTO_SUPERVISE_ALLOWED_DECISION_SCOPE_KINDS.has(scopeKind)) {
      return 'hard_gate_hold';
    }
  }

  // Mirror Core `is_user_gate_todo_item`: when task_class is absent, inspect typed action_kind only.
  if (!normalizedClass) {
    const actionKind = task.actionKind?.trim().toLowerCase() ?? '';
    if (actionKind && USER_GATE_ACTION_KIND_HINTS.some(hint => actionKind.includes(hint))) {
      return 'hard_gate_hold';
    }
  }

  const rec = task.superviseRecommendation;
  if (rec && rec.reversible === false) return 'hard_gate_hold';
  if (task.state === 'open' && rec && rec.reversible === true && rec.action === 'complete') {
    return 'direct_typed_resolve';
  }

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
      directResolve: [],
      agentSupervise: [],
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
  // Deferred and blocked user todos remain visible in `items` but are excluded from auto-supervision.
  const directResolve = items.filter(item => item.lane === 'direct_typed_resolve' && item.task.state === 'open');
  const agentSupervise = items.filter(item => item.lane === 'agent_supervise' && item.task.state === 'open');
  const autoEligible = items.filter(
    item => (item.lane === 'direct_typed_resolve' || item.lane === 'agent_supervise') && item.task.state === 'open',
  );
  const hardGateHold = items.filter(item => item.lane === 'hard_gate_hold');

  return {
    openCount,
    listedOpenCount,
    hiddenOpenCount,
    blockingCount: items.filter(item => item.blocking).length,
    items,
    directResolve,
    agentSupervise,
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
  onlyIds?: readonly string[],
): string {
  const allowedSet = onlyIds ? new Set(onlyIds) : null;
  const targets = plan.agentSupervise.filter(item => !allowedSet || allowedSet.has(item.task.id));
  if (targets.length === 0) return '';
  const todoLines = targets.map(({ task }) => `- \`${task.id}\`: ${compactTitle(task.title)}`).join('\n');
  const hiddenNote = plan.hiddenOpenCount > 0
    ? tFor(loc, 'loopx.todoDock.promptHiddenNote', plan.hiddenOpenCount)
    : '';
  return tFor(loc, 'loopx.todoDock.promptBody', todoLines) + hiddenNote;
}
