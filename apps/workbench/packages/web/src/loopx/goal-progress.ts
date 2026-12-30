/**
 * Pure presentation derivation for the Goal Overview distance ruler:
 * answers "where progress is now, where the goal target is, and how far remains"
 * strictly from LoopX's existing typed Goal detail, acceptance contract, and host turns.
 *
 * Honesty invariants:
 * - Never invents a percentage when no acceptance checks/requirements or todos carry totals (No Silent Zero).
 * - Never claims 100% goal completion while a check/gate failed, an owner gate is pending,
 *   a declared acceptance gap remains, or open todos still wait.
 * - Derives observed liveness exclusively from `hostTurns` (`turn_open`), never from stored status.
 */
import { criterionStates, gateCounts, summarizeOutcomeRequirements, technicalAcceptanceTree, type AcceptanceTreeView, type Contract, type Observation, type Outcome } from './acceptance';
import type { LoopxGoalDetail } from './goal-detail';
import { isPlaceholderGoalText } from './goal-summary';
import { countHostTurnStates, type LoopxGoal } from './status';

export type GoalDistanceBasis =
  | 'acceptance_gates'
  | 'acceptance_checks'
  | 'acceptance_outcomes'
  | 'todos'
  | 'unmeasured';

export type GoalDistanceTone = 'progress' | 'attention' | 'danger' | 'reached' | 'unmeasured';

export interface GoalDistanceBlocker {
  id: string;
  kind:
    | 'owner_gate'
    | 'failed_checks'
    | 'user_todos'
    | 'gaps'
    | 'unverified_checks'
    | 'agent_todos';
  count: number;
  targetSection: 'acceptance' | 'tasks';
}

export interface GoalDistanceSummary {
  basis: GoalDistanceBasis;
  tone: GoalDistanceTone;
  /** Authoritative ratio when measurable; null when unmeasured (No Silent Zero). */
  completed: number | null;
  total: number | null;
  remainingCount: number | null;
  /** Raw percentage (0..100) when measurable; null when unmeasured. */
  percent: number | null;
  /** Visual bar fill (0..100), clamped below 100 when blockers prevent claiming goal completion. */
  barPercent: number | null;
  /** True only when all measurable items passed AND zero blockers/gaps/open todos remain. */
  reached: boolean;
  /** True when failed checks, pending owner gate, or declared gaps block claiming completion. */
  blocked: boolean;
  /** Concise non-placeholder target objective text, or null when none is declared. */
  targetText: string | null;
  /** Observed live host turns (strictly from `hostTurns`, never guessed from status). */
  observedLiveTurns: number;
  /** Ordered concrete remaining blockers/items separating current progress from the finish line. */
  blockers: GoalDistanceBlocker[];
  /** Explicit failure/incomplete status flag from Core. */
  incompleteState: boolean;
}

const INCOMPLETE_STATUSES = new Set([
  'state_incomplete',
  'state_projection_gap',
  'run_artifact_missing',
]);

function pickTargetText(
  goal: LoopxGoal | undefined,
  tree: AcceptanceTreeView | null,
  contract: Contract | null,
): string | null {
  const candidates = [
    tree?.objective,
    contract?.checks?.objective,
    goal?.objective,
  ];
  for (const raw of candidates) {
    const trimmed = typeof raw === 'string' ? raw.trim() : '';
    if (trimmed && !isPlaceholderGoalText(trimmed)) return trimmed;
  }
  return null;
}

function summarizeBasis(
  detail: LoopxGoalDetail,
  tree: AcceptanceTreeView | null,
  contract: Contract | null,
  outcomes: readonly Outcome[],
): {
  basis: GoalDistanceBasis;
  completed: number | null;
  total: number | null;
  failedChecks: number;
  unverifiedChecks: number;
} {
  // 1. Prefer AcceptanceTree gates when configured.
  const technical = technicalAcceptanceTree(tree);
  if (technical?.gates.length) {
    const { passed, failed, total, unverified } = gateCounts(technical);
    return {
      basis: 'acceptance_gates',
      completed: passed,
      total,
      failedChecks: failed,
      unverifiedChecks: unverified,
    };
  }

  // Without a tree, use Core's outcome rows before falling back to technical checks.
  const summary = summarizeOutcomeRequirements(outcomes);
  if (summary.totalRequirements) {
    return {
      basis: 'acceptance_outcomes',
      completed: summary.accepted,
      total: summary.totalRequirements,
      failedChecks: summary.failed,
      unverifiedChecks: summary.totalRequirements - summary.accepted - summary.failed,
    };
  }

  const checks = contract?.checks;
  if (checks?.criteria.length) {
    const states = criterionStates(checks);
    const completed = states.filter(c => c.state === 'accepted').length;
    const failedChecks = states.filter(c => c.state === 'failed').length;
    return {
      basis: 'acceptance_checks',
      completed,
      total: states.length,
      failedChecks,
      unverifiedChecks: states.length - completed - failedChecks,
    };
  }

  // Otherwise fall back to authoritative todo counts when any todos exist.
  const totalTodos = Math.max(0, detail.userTodos.total + detail.agentTodos.total);
  if (totalTodos > 0) {
    const doneTodos = Math.max(
      0,
      Math.min(totalTodos, detail.userTodos.done + detail.agentTodos.done),
    );
    return {
      basis: 'todos',
      completed: doneTodos,
      total: totalTodos,
      failedChecks: 0,
      unverifiedChecks: 0,
    };
  }

  // 5. No measurable items exist — stay honestly unmeasured (No Silent Zero).
  return {
    basis: 'unmeasured',
    completed: null,
    total: null,
    failedChecks: 0,
    unverifiedChecks: 0,
  };
}

export function deriveGoalDistance(input: {
  detail: LoopxGoalDetail;
  goal?: LoopxGoal;
  tree?: AcceptanceTreeView | null;
  observation?: Observation | null;
  treeContract?: Contract;
}): GoalDistanceSummary {
  const { detail } = input;
  const goal = input.goal && input.goal.goalId === detail.goalId ? input.goal : undefined;
  const rawObservation = input.observation ?? goal?.acceptance ?? null;
  const observation = rawObservation && rawObservation.goalId === detail.goalId ? rawObservation : null;
  const parent = observation?.contract ?? null;
  const parentTree = parent?.acceptanceTree;
  // A gate-free tree still owns its checks. Never fall back to a different read's receipt.
  const useParent = !input.tree || (parentTree && parentTree.revision > input.tree.revision);
  const tree = useParent ? parentTree ?? null : input.tree ?? null;
  const contract = useParent ? parent : input.treeContract ?? parent;
  const outcomes = contract?.outcomes ?? [];

  const { basis, completed, total, failedChecks, unverifiedChecks } = summarizeBasis(
    detail,
    tree,
    contract,
    outcomes,
  );

  const pendingOwnerGate = Boolean(tree?.pendingOwnerGate);
  const gapCount = observation?.gaps?.length ?? 0;
  const openUserTodos = Math.max(0, detail.userTodos.open);
  const openAgentTodos = Math.max(0, detail.agentTodos.open);
  const totalTodos = Math.max(0, detail.userTodos.total + detail.agentTodos.total);
  const rawStatus = detail.status ?? goal?.status ?? null;
  const incompleteState = Boolean(rawStatus && INCOMPLETE_STATUSES.has(rawStatus));

  const observedLiveTurns = countHostTurnStates(detail.hostTurns ?? goal?.hostTurns).live;

  // Assemble concrete remaining blockers separating current progress from the Goal finish line.
  const blockers: GoalDistanceBlocker[] = [];
  if (pendingOwnerGate) {
    blockers.push({ id: 'owner_gate', kind: 'owner_gate', count: 1, targetSection: 'acceptance' });
  }
  if (failedChecks > 0) {
    blockers.push({ id: 'failed_checks', kind: 'failed_checks', count: failedChecks, targetSection: 'acceptance' });
  }
  if (openUserTodos > 0) {
    blockers.push({ id: 'user_todos', kind: 'user_todos', count: openUserTodos, targetSection: 'tasks' });
  }
  if (gapCount > 0) {
    blockers.push({ id: 'gaps', kind: 'gaps', count: gapCount, targetSection: 'acceptance' });
  }
  if (unverifiedChecks > 0) {
    blockers.push({ id: 'unverified_checks', kind: 'unverified_checks', count: unverifiedChecks, targetSection: 'acceptance' });
  }
  if (openAgentTodos > 0) {
    blockers.push({ id: 'agent_todos', kind: 'agent_todos', count: openAgentTodos, targetSection: 'tasks' });
  }

  const remainingCount = completed !== null && total !== null ? Math.max(0, total - completed) : null;
  const percent =
    completed !== null && total !== null && total > 0
      ? Math.max(0, Math.min(100, Math.round((completed / total) * 100)))
      : null;

  // Technical gate coverage and outcome coverage are separate. A green tree
  // cannot certify an unmet requirement, nor can a task count fill a missing read.
  const outcomeGap = outcomes.some(out => out.requirements.some(req => req.status !== 'accepted'));
  const hasHardBlocker =
    !!outcomeGap ||
    observation?.coverage === 'unavailable' ||
    !!observation?.truncated ||
    !!observation?.missingSources.length ||
    pendingOwnerGate ||
    failedChecks > 0 ||
    gapCount > 0 ||
    incompleteState;
  const hasRemainingWork =
    (remainingCount !== null && remainingCount > 0) ||
    openUserTodos > 0 ||
    (totalTodos > 0 && openAgentTodos > 0);
  const reached = basis !== 'unmeasured' && percent === 100 && !hasHardBlocker && !hasRemainingWork;

  // Never visually fill 100% if a blocker or remaining work prevents claiming goal completion.
  const barPercent =
    percent === null
      ? null
      : reached
        ? 100
        : percent === 100 && (hasHardBlocker || hasRemainingWork)
          ? 92
          : percent;

  const tone: GoalDistanceTone =
    basis === 'unmeasured'
      ? hasHardBlocker || openUserTodos > 0
        ? failedChecks > 0 || incompleteState
          ? 'danger'
          : 'attention'
        : 'unmeasured'
      : reached
        ? 'reached'
        : failedChecks > 0 || incompleteState
          ? 'danger'
          : pendingOwnerGate || openUserTodos > 0 || gapCount > 0 || (hasHardBlocker && percent === 100)
            ? 'attention'
            : 'progress';

  return {
    basis,
    tone,
    completed,
    total,
    remainingCount,
    percent,
    barPercent,
    reached,
    blocked: hasHardBlocker,
    targetText: pickTargetText(goal, tree, contract),
    observedLiveTurns,
    blockers: blockers.slice(0, 4),
    incompleteState,
  };
}
