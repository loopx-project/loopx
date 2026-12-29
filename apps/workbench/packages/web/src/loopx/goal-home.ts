import {
  A2UI_CATALOG_ID, A2UI_VERSION, bind, metricChange, metricReadingState,
  type A2UIComponent, type A2UISurfaceSpec, type GoalSurfaceDataModel,
} from '../a2ui/goal-surface';
import { t } from '../i18n';
import { prioritizeOutcomes, summarizeGateCandidateScope, type AcceptanceTreeView, type ProjectedGate, type Gap } from './acceptance';
import type { LoopxGoalDetail, LoopxTodoItem } from './goal-detail';
import type { GoalSection } from './goal-navigation';
import { executionNext, isPlaceholderGoalText, isRedundantGoalSummary, passedCandidateLabel, repeatsCompletion } from './goal-summary';
import type { LoopxGoal } from './status';
import { isTaskDone, type TodoDetail } from './tasks';

export type HomeDestination = Extract<GoalSection, 'acceptance' | 'tasks' | 'files'>;

// Presentation only. This describes the illustration, never lifecycle or worker activity.
export type HomeScene = 'start' | 'decision' | 'work' | 'observation' | 'review' | 'unavailable';

export interface RequirementTarget { outcomeId: string; requirementId: string }

function gateTarget(gate: ProjectedGate): Pick<HomeTarget, 'acceptance'> {
  return { acceptance: gate.requirementOutcomeId
    ? { outcomeId: gate.requirementOutcomeId, requirementId: gate.id }
    : { gateId: gate.id } };
}

export interface HomeTarget {
  task?: { todoId: string; outcomeId?: string; role?: TodoDetail['role'] };
  acceptance?: RequirementTarget | { gateId: string } | { ownerId: string } | { gap: Gap } | { outcomeId: string; todoId: string };
}

export interface GoalPulseTurn {
  id: string;
  turnNumber: number;
  source: string;
  status: string;
  title: string;
  evidenceSummary?: string | null;
  startedAt?: string | null;
  updatedAt?: string | null;
}

export interface GoalPulseSnapshot {
  legacy?: boolean;
  turns: readonly GoalPulseTurn[];
  budget: {
    autoTurnCount?: number;
    budgetRatio?: number | null;
    tokensUsed?: number | null;
    tokenBudget?: number | null;
  };
  coverage?: {
    truncated?: boolean;
    turnsReturned?: number;
    bounded?: boolean;
  } | null;
}

function pulseTimestamp(value: string | null | undefined): number | null {
  if (!value) return null;
  const parsed = Date.parse(value);
  return Number.isFinite(parsed) ? parsed : null;
}

/**
 * The one-line long-horizon reading: observed automatic turns, the next Core monitor due time,
 * and the newest actual progress. No scheduler is inferred when the detail read is absent.
 */
export function goalPulse(
  detail: Pick<LoopxGoalDetail, 'monitors'> & Partial<Pick<LoopxGoalDetail, 'agentTodos'>> | null | undefined,
  snapshot: GoalPulseSnapshot | null | undefined,
  latestProgress?: string | null,
  now = Date.now(),
  latestProgressAt?: string | null,
) {
  const valid = !!snapshot && !snapshot.legacy;
  const autoTurns = valid ? snapshot.turns.filter(turn => turn.source === 'auto_turn') : [];
  const windowAutoCount = autoTurns.length;
  const budgetCount = valid ? snapshot.budget.autoTurnCount : undefined;
  const budgetAutoCount = typeof budgetCount === 'number' && Number.isSafeInteger(budgetCount) && budgetCount >= 0
    ? budgetCount : null;
  // The budget summary is computed before the 40-row presentation window. Keep it as a lower bound
  // whenever coverage is incomplete; the rows alone cannot prove an empty or exact total.
  const autoCount = Math.max(windowAutoCount, budgetAutoCount ?? 0);
  const autoTruncated = valid && snapshot.coverage?.truncated === true;
  const autoCountExact = valid && snapshot.coverage?.truncated === false;
  const autoIdle = valid && autoCount === 0 && !autoTruncated
    && (autoCountExact || budgetAutoCount === 0);
  const latestAuto = autoTurns.at(-1) ?? null;
  const monitors = detail?.monitors ?? [];
  let dueCount = 0;
  let nextMonitor: LoopxGoalDetail['monitors'][number] | null = null;
  let nextAt = Number.POSITIVE_INFINITY;
  for (const monitor of monitors) {
    if (!monitor.nextDueAt) continue;
    const at = Date.parse(monitor.nextDueAt);
    if (!Number.isFinite(at)) continue;
    if (at <= now) dueCount += 1;
    if (at < nextAt) { nextAt = at; nextMonitor = monitor; }
  }
  const progress = latestProgress?.trim() || null;
  const autoRecent = latestAuto?.evidenceSummary?.trim() || latestAuto?.title?.trim() || null;
  const autoAt = pulseTimestamp(latestAuto?.updatedAt) ?? pulseTimestamp(latestAuto?.startedAt);
  const progressAt = pulseTimestamp(latestProgressAt);
  let recent = autoRecent || progress;
  let secondaryRecent: string | null = null;
  if (progress && autoRecent && progress !== autoRecent) {
    if (autoAt != null && progressAt != null) {
      recent = autoAt > progressAt ? autoRecent : progress;
    } else {
      // Without two trustworthy timestamps, never let an old auto turn silently replace Core's latest-progress note.
      recent = progress;
      secondaryRecent = autoRecent;
    }
  }
  return {
    turnRead: valid,
    autoCount,
    windowAutoCount,
    budgetAutoCount,
    autoTruncated,
    autoCountExact,
    autoIdle,
    autoRunning: autoTurns.some(turn => turn.status === 'running'),
    autoQueued: autoTurns.some(turn => turn.status === 'queued'),
    latestAuto,
    last: valid ? snapshot.turns.at(-1) ?? null : null,
    budgetRatio: valid ? snapshot.budget.budgetRatio ?? null : null,
    tokensUsed: valid ? snapshot.budget.tokensUsed ?? null : null,
    tokenBudget: valid ? snapshot.budget.tokenBudget ?? null : null,
    monitorCount: monitors.length,
    // A truncated Todo listing cannot prove that there are no other monitors or that this is the first due one.
    monitorsComplete: detail?.agentTodos?.complete ?? false,
    dueCount,
    nextMonitor,
    recent,
    latestProgress: progress,
    autoRecent,
    secondaryRecent,
  };
}

export interface Direction extends HomeTarget {
  task?: Pick<TodoDetail, 'todoId' | 'role'>;
  id: string;
  title: string;
  reason: string;
  source: string;
  evidence: string;
  objective?: string | null;
  destination: HomeDestination | 'draft';
  basis?: GoalSurfaceDataModel;
  outdated?: boolean;
  trials?: Direction[];
  trialId?: string;
}

/** The same bound sources, compact on the page and expanded when previewing an idea. */
export function homeBasis(data: GoalSurfaceDataModel, expanded: boolean): A2UISurfaceSpec {
  const nodes: A2UIComponent[] = [];
  if (data.table) nodes.push({ id: 'checks', type: 'DataTable', title: t('loopx.accept.title'), table: bind('/table') });
  if (data.checklist?.length) nodes.push({ id: 'work', type: 'Checklist', title: t('loopx.tabTasks'), items: bind('/checklist') });
  if (data.evidence?.length) nodes.push({ id: 'observations', type: 'EvidenceList', items: bind('/evidence') });
  if (data.hypotheses?.length) nodes.push({ id: 'tests', type: 'HypothesisTree', items: bind('/hypotheses') });
  if (data.solutions?.length) nodes.push({ id: 'options', type: 'SolutionCompare', items: bind('/solutions'), selectedId: bind('/selectedSolutionId') });
  if (data.memory?.length) nodes.push({ id: 'lessons', type: 'MemoryList', items: bind('/memory') });
  if (data.metric) nodes.push({
    id: 'reading', type: 'MetricCard', label: bind('/metric/label'), value: bind('/metric/current'), unit: bind('/metric/unit'),
    target: bind('/metric/target'), direction: bind('/metric/direction'), freshness: bind('/metric/freshness'),
    sparkline: bind('/metric/history'), observedAt: bind('/metric/observedAt'), delta: metricChange(data.metric) ? bind('/metric/delta') : null,
    note: data.loop && !data.metric.delta && (data.metric.watch?.cycleId !== data.loop.cycleId || data.metric.watch?.beforeValue == null)
      ? t('loopx.home.noBaseline') : bind('/metric/reason'),
  });
  const children = nodes.map(node => node.id);
  nodes.push(expanded ? { id: 'root', type: 'Stack', children }
    : { id: 'root', type: 'Section', title: t('loopx.home.basis'), children });
  return { version: A2UI_VERSION, catalogId: A2UI_CATALOG_ID, surfaceId: 'goal-home', rootId: 'root', components: nodes };
}

/** Reading suggestions only. Neither their order nor the reader's choice changes Core priority. */
export function goalHome(detail: LoopxGoalDetail | null, goal: LoopxGoal | undefined, tree: AcceptanceTreeView | null,
  observations?: GoalSurfaceDataModel, now = Date.now()) {
  const title = [goal?.title, detail?.title].find(text => text && text !== (detail?.goalId ?? goal?.goalId) && !isPlaceholderGoalText(text));
  const objective = !isPlaceholderGoalText(goal?.objective) ? goal?.objective : null;
  const heading = title && !isRedundantGoalSummary(objective, title) ? title : objective || title;
  const directions: Direction[] = [];
  if (!detail) return { title, heading, objective, directions };
  const gate = tree?.pendingOwnerGate;
  // Changing the underlying task, decision or supporting text invalidates a preview or pick.
  const add = (key: string, title: string, reason: string, destination: Direction['destination'], source: string, evidence: string,
    basis?: Omit<GoalSurfaceDataModel, 'goal'>, link?: Pick<Direction, 'task' | 'acceptance'>) => {
    const id = JSON.stringify([key, link, gate?.gateId, gate?.reason, objective, title, reason, evidence, destination, basis]);
    const direction: Direction = { id, title, reason, source, evidence, destination, ...link, objective,
      basis: basis && { goal: { id: detail.goalId, title: detail.title }, ...basis } };
    directions.push(direction);
    return direction;
  };
  const distinct = (text: string) => !isRedundantGoalSummary(title, text) && !isRedundantGoalSummary(objective, text);
  const acceptance = goal?.acceptance?.goalId === detail.goalId ? goal.acceptance : null;
  const hasAcceptanceCriteria = !!tree?.gates.length || !!acceptance?.contract?.checks?.criteria.length;
  const failed = tree?.gates.find(row => row.verdict === 'failed');
  const gap = acceptance?.coverage === 'unavailable' ? undefined : acceptance?.gaps.find(row => row.reason);
  const unverified = tree?.gates.find(row => row.verdict === 'unverified');
  const user = detail.userTodos.items.find(row => row.status === 'open' && distinct(row.text));
  const monitorIds = new Set(detail.monitors.map(row => row.todoId));
  const monitorText = new Set(detail.monitors.map(row => row.title.trim()));
  const workItems = detail.agentTodos.items.filter(row => {
    if (!monitorIds.has(row.id)) return row.status === 'open' && distinct(row.text);
    monitorText.add(row.text.trim());
    return false;
  });
  const next = [detail.nextAction, detail.recommendedAction, acceptance?.nextAction].find(text =>
    text && distinct(text) && !isRedundantGoalSummary(user?.text, text)
    && !monitorText.has(text.trim()));
  const agent = workItems.find(row => row.text.trim() === next?.trim()) ?? workItems[0];
  // Shorten only the exact Workbench creation template. Keep the task ID and original checklist.
  const completion = acceptance?.contract?.outcomes.find(row => row.id === 'goal-creation')
    ?.requirements.find(row => row.id === 'completion')?.description;
  const initial = (item: LoopxTodoItem) => repeatsCompletion(item.text, completion);
  const taskTitle = (item: LoopxTodoItem) => item !== user && initial(item) ? t('loopx.home.slice') : item.text;
  const repeated = completion && unverified?.id === 'completion' && unverified.title === completion;
  const check = t('loopx.accept.title');
  const taskLabel = t('loopx.tabTasks');

  const checks = [failed, unverified].flatMap(row => row ? [{ cells: [
    [t(row.verdict === 'failed' ? 'loopx.accept.status.failed' : 'loopx.accept.status.unverified'), row.title].join(' · '),
    row.thresholdLabel || t('loopx.accept.unknown'),
  ] }] : []);
  if (gap?.reason) checks.unshift({ cells: [gap.reason, gap.evidenceRequired || t('loopx.accept.unknown')] });
  const table = { headers: [t('loopx.accept.checks'), t('loopx.accept.required')], rows: checks };
  const taskBasis = (item: LoopxTodoItem, role: 'user' | 'agent') => ({
    id: role + ':' + item.id, text: item.text, owner: t(role === 'user' ? 'a2ui.synth.you' : 'a2ui.synth.agent'), done: false,
  });
  const addTask = (key: string, item: LoopxTodoItem, role: 'user' | 'agent') => {
    const label = taskTitle(item);
    const source = t(role === 'user' ? 'loopx.tasks.needsYou' : 'loopx.agentTodos');
    const guard = acceptance?.coverage === 'partial'
      ? acceptance.guards.find(row => row.todoId === item.id && (row.reason || row.evidenceRequired)) : undefined;
    const reason = [item.note, guard?.evidenceRequired, item.evidence, guard?.reason].find(text => text && text !== label)
      || (label !== item.text ? t('loopx.home.trialReason') : source);
    const rows = guard ? [{ cells: [guard.reason || label, guard.evidenceRequired || t('loopx.accept.unknown')] }, ...checks] : checks;
    // A task alone is already readable on the card. Keep its original text if shortened.
    const basis = rows.length || label !== item.text ? {
      ...(rows.length > 0 && { table: { ...table, rows } }),
      ...(label !== item.text && { checklist: [taskBasis(item, role)] }),
    } : undefined;
    add(key, label, reason, 'tasks', source, item.text, basis, { task: { todoId: item.id, role } });
  };
  if (gate) add(`owner:${gate.gateId}`, t('loopx.home.owner'), gate.reason, 'acceptance', check, gate.reason, undefined, { acceptance: { ownerId: gate.gateId } });
  if (user) addTask('user', user, 'user');
  else if (detail.userTodos.open > 0) add('user', t('loopx.distance.blocker.userTodos', detail.userTodos.open),
    t('loopx.home.userReason'), 'tasks', taskLabel, t('loopx.distance.blocker.userTodos', detail.userTodos.open));
  if (failed) add(`failed:${failed.id}`, t('loopx.home.failed'), failed.title, 'acceptance', check, failed.title, { table }, gateTarget(failed));
  const data = observations?.goal.id === detail.goalId ? observations : undefined;
  const tasks = data?.executionTasks;
  const progress = data?.latestProgress;
  const delivery = executionNext(tasks, now);
  const gateScope = tree?.gates.length ? summarizeGateCandidateScope(tree.gates) : null;
  const prioritizedOutcomes = acceptance?.coverage === 'unavailable'
    ? []
    : prioritizeOutcomes(acceptance?.contract?.outcomes ?? []);
  const topUnmetOutcome = prioritizedOutcomes.find(outcome =>
    outcome.id !== 'goal-creation' && outcome.requirements.some(req => req.status !== 'accepted'));
  if (delivery && !delivery.secondary) {
    const { item } = delivery;
    add('dispatch:' + item.id, delivery.title, item.errorMessage || item.resultSummary || progress || item.agent,
      'draft', taskLabel, item.title);
  }
  if (gap?.reason) add('gap', gap.resolutionHint || t('loopx.home.gap'), gap.reason, 'acceptance', check, gap.reason, { table }, { acceptance: { gap } });
  if (gateScope?.hasBasisMismatch) {
    const refText = passedCandidateLabel(gateScope);
    add('candidate-mismatch', t('loopx.home.candidateMismatchTitle'), t('loopx.home.candidateMismatchReason', refText),
      'acceptance', check, refText);
  }
  if (topUnmetOutcome && !gap?.reason && !failed) {
    const unmetReq = topUnmetOutcome.requirements.find(req => req.status === 'failed')
      ?? topUnmetOutcome.requirements.find(req => req.status !== 'accepted');
    if (unmetReq && distinct(topUnmetOutcome.objective || unmetReq.description)) {
      add('outcome:' + topUnmetOutcome.id, topUnmetOutcome.objective || unmetReq.description,
        unmetReq.description || t('loopx.home.gap'), 'acceptance', check, unmetReq.description, undefined,
        unmetReq.id ? { acceptance: { outcomeId: topUnmetOutcome.id, requirementId: unmetReq.id } } : undefined);
    }
  }
  if (!delivery || delivery.secondary) {
    const checkRow = data?.deliveryChecks?.find(row => {
      if (row.source !== 'core') return false;
      if (row.group !== 'failed') return row.group === 'running' || row.group === 'awaitingReview';
      // Delivery groups combine blocked and failed. Only a matching Todo can establish failure.
      const group = row.role === 'user' ? detail.userTodos : row.role === 'agent' ? detail.agentTodos : null;
      return group?.items.some(todo => todo.id === row.id && todo.status === 'failed');
    });
    if (checkRow) {
      const action = checkRow.group === 'failed' ? 'fix' : checkRow.group === 'awaitingReview' ? 'verify' : 'follow';
      add('todo:' + checkRow.id, t(`loopx.delivery.${action}`, checkRow.title), taskLabel, 'tasks', taskLabel, checkRow.title);
    }
  }
  if (next && !isRedundantGoalSummary(agent?.text, next)) add('core', next, t('loopx.home.coreReason'), 'draft', t('loopx.home.core'), next);
  if (agent && !(initial(agent) && (tasks || progress || detail.agentTodos.done))) addTask('agent', agent, 'agent');
  if (unverified) add(`verify:${unverified.id}`, t('loopx.home.verify'), repeated && objective?.includes(completion) ? t('loopx.home.finishReason') : unverified.title,
    'acceptance', check, unverified.title, { table }, gateTarget(unverified));
  if (delivery?.secondary) {
    const { item } = delivery;
    add('dispatch-secondary:' + item.id, delivery.title,
      t(delivery.stale ? 'loopx.home.staleFailureReason' : 'loopx.home.undatedFailureReason',
        item.errorMessage || item.resultSummary || item.agent),
      'draft', taskLabel, item.title);
  }

  // Only the validated Explore document can supply observations. Surface marks never set task state.
  const finding = data?.evidence?.find(row => row.severity === 'high') ?? data?.evidence?.[0];
  const metric = data?.metric;
  const state = metricReadingState(metric);
  const reading = metric && state !== 'unavailable' ? metric : undefined;
  const measurement = { metric: reading ?? null, loop: data?.loop ?? null };
  const context = { ...measurement, evidence: finding ? [finding] : [] };
  const hypothesis = data?.hypotheses?.find(row => row.status === 'testing');
  const solutions = data?.solutions?.slice(0, 2);
  const lesson = data?.memory?.find(row => row.verdict === 'regressed');
  const observed = !!(reading || finding || hypothesis || solutions?.length || lesson);
  if (finding) add('finding', t('loopx.home.reproduce', finding.title), finding.detail || t('loopx.home.reproduceReason'),
    'draft', finding.source, finding.detail, context);
  if (hypothesis) add('hypothesis', t('loopx.home.test', hypothesis.title), hypothesis.note || t('loopx.home.testReason'),
    'draft', t('a2ui.hypothesis.title'), hypothesis.note, { ...context, hypotheses: [hypothesis] });
  if (solutions?.length === 2) {
    const evidence = solutions.map(s => s.summary);
    if (finding) evidence.push(finding.source, finding.title, finding.detail);
    const pair = add('solutions', t('loopx.home.compare'), t('loopx.home.pair', solutions[0].title, solutions[1].title),
      'draft', t('a2ui.solution.title'), evidence.join('\n'),
      { ...context, solutions, selectedSolutionId: data?.selectedSolutionId ?? null });
    // Trying a question locally must never move the daemon's selectedSolutionId.
    pair.trials = solutions.map(solution => ({
      ...pair, id: JSON.stringify([pair.id, solution.id]), trialId: solution.id, title: t('loopx.home.tryFirst', solution.title),
      reason: solution.summary, evidence: [pair.reason, ...evidence.filter(line => line !== solution.summary)].join('\n'),
    }));
  }
  if (reading) {
    const stale = state === 'stale';
    add('metric', t(stale ? 'loopx.home.recheck' : 'loopx.home.measure', reading.label),
      t(stale ? 'loopx.home.staleReason' : 'loopx.home.measureReason'), 'draft', t('a2ui.catalog.role.metric'),
      reading.reason || '', measurement);
  }
  if (lesson) add('regression', t('loopx.home.counter'), lesson.text, 'draft', t('a2ui.memory.title'), lesson.text,
    { ...measurement, memory: [lesson] });

  const scene: HomeScene = gate || user || detail.userTodos.open ? 'decision'
    : failed || gap || unverified ? 'review' : observed ? 'observation' : agent || next ? 'work' : 'start';
  const pending = failed ?? unverified;
  const requirement = gap?.evidenceRequired || [pending?.title, pending?.thresholdLabel].filter(Boolean).join(' ');
  const focus = user ?? agent;
  const other = workItems.find(row => row !== agent);
  const completed = detail.agentTodos.items.find(item => isTaskDone(item.status) && distinct(item.text) && !initial(item));
  if (tasks || progress) {
    const last = delivery?.item ?? tasks?.items[0];
    const evidence = last?.errorMessage || last?.resultSummary || progress || last?.title || '';
    if (!directions.length) {
      const remaining = tasks?.items.find(item => item.status !== 'completed');
      const label = remaining ? t('loopx.delivery.continue', remaining.title) : t('loopx.home.reviewResults');
      add('results', label, evidence, 'draft', taskLabel, evidence);
    }
    const experiment = tasks?.failed ? 'retry' : tasks?.awaitingReview ? 'e2e' : tasks?.running ? 'dependencies' : 'evidence';
    add('test-delivery', t(`loopx.delivery.${experiment}`), last?.title || evidence, 'draft', taskLabel, evidence);
    if (!data?.mountedVerifyTree && !hasAcceptanceCriteria) add('criteria', t('loopx.delivery.criteria'), t('loopx.home.testReason'), 'draft', check, evidence);
    return { title, heading, objective, directions, scene, reading, hasMetric: !!metric, completed };
  }
  if (requirement) {
    const proof = repeated && requirement === completion ? t('loopx.home.finish') : t('loopx.home.proof', requirement);
    add('proof', proof, focus ? t('loopx.home.cover', taskTitle(focus)) : t('loopx.home.testReason'),
      'draft', check, requirement, { table, checklist: focus ? [taskBasis(focus, user ? 'user' : 'agent')] : [] });
  } else if (focus && !other) {
    add('trial', t('loopx.home.trial', taskTitle(focus)), t('loopx.home.trialReason'), 'draft', taskLabel, focus.text,
      { checklist: [taskBasis(focus, user ? 'user' : 'agent')] });
  }
  if (agent && other) add('order', t('loopx.home.parallel'), t('loopx.home.order', taskTitle(agent), taskTitle(other)),
    'draft', taskLabel, other.text, { checklist: [agent, other].map(row => taskBasis(row, 'agent')) });
  if (other) addTask('other', other, 'agent');

  // An objective alone supports questions to try, never a claim that files, results or checks exist.
  if (objective) {
    const suggest = (id: string, label: string, reason: string, section: Direction['destination'] = 'draft') =>
      add(id, label, reason, section, t('loopx.home.summary'), objective);
    const bare = !directions.length;
    const criteria = hasAcceptanceCriteria ? 'acceptance' : 'draft';
    if (bare && (detail.agentTodos.done || detail.userTodos.done)) suggest('results', t('loopx.home.reviewResults'), t('loopx.home.userReason'));
    else if (bare) suggest('slice', t('loopx.home.slice'), t('loopx.home.sliceReason'));
    if (data?.verifySummary?.packStatus === 'absent' && !hasAcceptanceCriteria) suggest('criteria', t('loopx.delivery.criteria'), t('loopx.home.testReason'));
    else suggest('output', t('loopx.home.output'), t('loopx.home.outputReason'), 'files');
    if (bare || directions.length < 4) suggest('finish', t('loopx.home.finish'), t('loopx.home.finishReason'), criteria);
    if (bare || directions.length < 4) suggest('risk', t('loopx.home.risk'), t('loopx.home.riskReason'));
    if (bare) {
      suggest('compare', t('loopx.home.compare'), t('loopx.home.compareReason'), 'files');
      suggest('counter', t('loopx.home.counter'), t('loopx.home.counterReason'), criteria);
      suggest('parallel', t('loopx.home.parallel'), t('loopx.home.parallelReason'));
    }
  }
  return { title, heading, objective, directions, scene, reading, hasMetric: !!metric, completed };
}
