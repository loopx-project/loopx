/**
 * Thin instruction builder over the single Core-owned Goal User Todo supervision plan
 * (`GET /api/chat/goals/<id>/todo-supervise`).
 *
 * All lane classification, fail-closed safety checks, blocking analysis, and ordering
 * live exclusively in Core (`loopx/control_plane/todos/supervise_plan.ts`).
 */
import { tFor, type Locale } from '../i18n';
import type {
  CoreTodoSuperviseLane,
  CoreTodoSupervisePlan,
  CoreTodoSupervisePlanItem,
} from './tasks';

export type {
  CoreTodoSuperviseLane,
  CoreTodoSupervisePlan,
  CoreTodoSupervisePlanItem,
};

export function isNormalizedUserGateClass(taskClass: string | null | undefined): boolean {
  return taskClass?.trim().toLowerCase() === 'user_gate';
}

export function supervisePlanSignature(
  plan: CoreTodoSupervisePlan,
  agentIds: readonly string[] = plan.agentSuperviseIds,
): string {
  const ordered = [...new Set(agentIds)].sort();
  return [plan.goalId, ordered.join(',')].join('|');
}

function compactTitle(title: string): string {
  return title.replace(/\s+/g, ' ').trim();
}

export function buildAutoSuperviseInstruction(
  plan: CoreTodoSupervisePlan,
  loc: Locale = 'zh',
  onlyIds?: readonly string[],
): string {
  const allowedSet = onlyIds ? new Set(onlyIds) : null;
  const coreAgentIds = new Set(plan.agentSuperviseIds);
  const targets = plan.items.filter(
    item => item.lane === 'agent_supervise'
      && item.eligible
      && coreAgentIds.has(item.todoId)
      && (!allowedSet || allowedSet.has(item.todoId)),
  );
  if (targets.length === 0) return '';
  const todoLines = targets
    .map(item => `- \`${item.todoId}\`: ${compactTitle(item.title)}`)
    .join('\n');
  const hiddenCount = Math.max(0, plan.openCount - plan.items.length);
  const hiddenNote = hiddenCount > 0
    ? tFor(loc, 'loopx.todoDock.promptHiddenNote', hiddenCount)
    : '';
  return tFor(loc, 'loopx.todoDock.promptBody', todoLines) + hiddenNote;
}
