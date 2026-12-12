import { t } from '../i18n';
import type { AcceptanceTreeView } from './acceptance';
import type { LoopxGoalDetail } from './goal-detail';
import type { GoalSection } from './goal-navigation';
import { isPlaceholderGoalText, isRedundantGoalSummary } from './goal-summary';
import type { LoopxGoal } from './status';
import type { TodoDetail } from './tasks';

export type HomeDestination = Extract<GoalSection, 'acceptance' | 'tasks' | 'files'>;

export interface Direction {
  id: string;
  title: string;
  reason: string;
  source: string;
  evidence: string;
  objective?: string | null;
  destination: HomeDestination | 'draft';
  task?: Pick<TodoDetail, 'todoId' | 'role'>;
}

/** Reading suggestions only. Neither their order nor the reader's choice changes Core priority. */
export function goalHome(detail: LoopxGoalDetail | null, goal: LoopxGoal | undefined, tree: AcceptanceTreeView | null) {
  const title = [goal?.title, detail?.title].find(text => text && text !== (detail?.goalId ?? goal?.goalId) && !isPlaceholderGoalText(text));
  const objective = !isPlaceholderGoalText(goal?.objective) ? goal?.objective : null;
  const heading = title && !isRedundantGoalSummary(objective, title) ? title : objective || title;
  const directions: Direction[] = [];
  if (!detail) return { title, heading, objective, directions };
  // Changing the underlying task, decision or supporting text invalidates a preview or pick.
  const add = (key: string, title: string, reason: string, destination: Direction['destination'], source: string, evidence: string, task?: Direction['task']) => {
    const id = JSON.stringify([key, task, objective, title, reason, evidence, destination]);
    directions.push({ id, title, reason, source, evidence, destination, task, objective });
  };
  const distinct = (text: string) => !isRedundantGoalSummary(title, text) && !isRedundantGoalSummary(objective, text);
  const acceptance = goal?.acceptance?.goalId === detail.goalId ? goal.acceptance : null;
  const gate = tree?.pendingOwnerGate;
  const failed = tree?.gates.find(row => row.verdict === 'failed');
  const gap = acceptance?.gaps.find(row => row.reason);
  const unverified = tree?.gates.find(row => row.verdict === 'unverified');
  const user = detail.userTodos.items.find(row => row.status === 'open' && distinct(row.text));
  const workItems = detail.agentTodos.items.filter(row => row.status === 'open' && distinct(row.text)
    && !detail.monitors.some(monitor => monitor.todoId === row.id));
  const next = [detail.nextAction, detail.recommendedAction].find(text => text && distinct(text) && !isRedundantGoalSummary(user?.text, text));
  const agent = workItems.find(row => row.text.trim() === next?.trim()) ?? workItems[0];
  const check = t('loopx.accept.title');
  const tasks = t('loopx.tabTasks');

  if (gate) add(`owner:${gate.gateId}`, t('loopx.home.owner'), gate.reason, 'acceptance', check, gate.reason);
  if (failed) add(`failed:${failed.id}`, t('loopx.home.failed'), failed.title, 'acceptance', check, failed.title);
  if (user) add('user', user.text, t('loopx.home.userReason'), 'tasks', t('loopx.tasks.needsYou'), user.text,
    { todoId: user.id, role: 'user' });
  else if (detail.userTodos.open > 0) add('user', t('loopx.distance.blocker.userTodos', detail.userTodos.open),
    t('loopx.home.userReason'), 'tasks', tasks, t('loopx.distance.blocker.userTodos', detail.userTodos.open));
  if (gap?.reason) add('gap', gap.resolutionHint || t('loopx.home.gap'), gap.reason, 'acceptance', check, gap.reason);
  if (next && !isRedundantGoalSummary(agent?.text, next)) add('core', next, t('loopx.home.coreReason'), 'draft', t('loopx.home.core'), next);
  if (agent) add('agent', agent.text, t('loopx.home.agentReason'), 'tasks', t('loopx.agentTodos'), agent.text,
    { todoId: agent.id, role: 'agent' });
  if (unverified) add(`verify:${unverified.id}`, t('loopx.home.verify'), unverified.title, 'acceptance', check, unverified.title);

  // An objective alone supports questions to try, never a claim that files, results or checks exist.
  if (objective) {
    const suggest = (id: string, label: string, reason: string, section: Direction['destination'] = 'draft') =>
      add(id, label, reason, section, t('loopx.home.summary'), objective);
    const work = user || agent ? 'tasks' : 'draft';
    const checks = tree?.gates.length || acceptance?.contract?.checks?.criteria.length ? 'acceptance' : 'draft';
    suggest('slice', t('loopx.home.slice'), t('loopx.home.sliceReason'));
    suggest('output', t('loopx.home.output'), t('loopx.home.outputReason'), 'files');
    suggest('finish', t('loopx.home.finish'), t('loopx.home.finishReason'), checks);
    suggest('risk', t('loopx.home.risk'), t('loopx.home.riskReason'), work);
    suggest('compare', t('loopx.home.compare'), t('loopx.home.compareReason'), 'files');
    suggest('counter', t('loopx.home.counter'), t('loopx.home.counterReason'), checks);
    suggest('parallel', t('loopx.home.parallel'), t('loopx.home.parallelReason'), work);
  }
  return { title, heading, objective, directions };
}
