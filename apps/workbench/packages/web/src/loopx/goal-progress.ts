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
import { gateCounts, technicalAcceptanceTree, type AcceptanceTreeView, type Contract, type Observation } from './acceptance';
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

  // 2. Otherwise use explicit configured acceptance checks + receipt results.
  const checks = contract?.checks ?? null;
  if (checks && checks.criteria.length > 0) {
    const total = checks.criteria.length;
    const byId = new Map<string, boolean>();
    for (const row of checks.receipt?.results ?? []) {
      byId.set(row.criterionId, row.passed);
    }
    let passed = 0;
    let failed = 0;
    let unverified = 0;
    for (const criterion of checks.criteria) {
      const result = byId.get(criterion.id);
      if (result === true) passed += 1;
      else if (result === false || criterion.oracleState === 'failed') failed += 1;
      else unverified += 1;
    }
    return {
      basis: 'acceptance_checks',
      completed: passed,
      total,
      failedChecks: failed,
      unverifiedChecks: unverified,
    };
  }

  // 3. Otherwise use outcome requirements when present.
  if (contract && contract.outcomes.length > 0) {
    const reqs = contract.outcomes.flatMap((o) => o.requirements);
    if (reqs.length > 0) {
      const total = reqs.length;
      let accepted = 0;
      let failed = 0;
      let unverified = 0;
      for (const req of reqs) {
        if (req.status === 'accepted') accepted += 1;
        else if (req.status === 'failed') failed += 1;
        else unverified += 1;
      }
      return {
        basis: 'acceptance_outcomes',
        completed: accepted,
        total,
        failedChecks: failed,
        unverifiedChecks: unverified,
      };
    }
  }

  // 4. Otherwise fall back to authoritative todo counts when any todos exist.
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
}): GoalDistanceSummary {
  const { detail } = input;
  const goal = input.goal && input.goal.goalId === detail.goalId ? input.goal : undefined;
  const rawObservation = input.observation ?? goal?.acceptance ?? null;
  const observation = rawObservation && rawObservation.goalId === detail.goalId ? rawObservation : null;
  const contract = observation?.contract ?? null;
  const contractTree = contract?.acceptanceTree ?? null;
  const tree = input.tree && contractTree
    ? (contractTree.revision > input.tree.revision ? contractTree : input.tree)
    : (input.tree ?? contractTree);

  const { basis, completed, total, failedChecks, unverifiedChecks } = summarizeBasis(
    detail,
    tree,
    contract,
  );

  const pendingOwnerGate = Boolean(tree?.pendingOwnerGate);
  const gapCount = observation?.gaps?.length ?? 0;
  const openUserTodos = Math.max(0, detail.userTodos.open);
  const openAgentTodos = Math.max(0, detail.agentTodos.open);
  const totalTodos = Math.max(0, detail.userTodos.total + detail.agentTodos.total);
  const rawStatus = detail.status ?? goal?.status ?? null;
  const incompleteState = Boolean(rawStatus && INCOMPLETE_STATUSES.has(rawStatus));
  const acceptanceCoverageUnavailable =
    observation?.coverage === 'unavailable' &&
    (basis === 'acceptance_gates' || basis === 'acceptance_checks' || basis === 'acceptance_outcomes');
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

  const hasHardBlocker =
    pendingOwnerGate ||
    failedChecks > 0 ||
    gapCount > 0 ||
    incompleteState ||
    acceptanceCoverageUnavailable;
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
          : pendingOwnerGate || openUserTodos > 0 || gapCount > 0 || acceptanceCoverageUnavailable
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
