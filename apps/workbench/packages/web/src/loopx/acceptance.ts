/**
 * Goal acceptance as the core owns it: outcome requirements, the configured checks and their last receipt,
 * the read-only observation (gaps, guards, next action) and the one write path (`/api/chat/goal-acceptance`).
 * Everything here is readback. The core decides what is accepted; this module never infers more than it says.
 */
import { ActionError } from './actions';
import { loopxApiPath } from './host-url';

export type AcceptanceStatus = 'unverified' | 'stale' | 'failed' | 'partial' | 'accepted' | 'held';
export type OracleState = 'unverified' | 'recorded' | 'current' | 'stale' | 'failed' | 'unavailable';

export interface OutcomeRequirement {
  id: string;
  description: string;
  status: AcceptanceStatus;
  /** The agent's own review, when it wrote one. Never an independent check. */
  review: { conclusion: 'met' | 'unmet' | 'uncertain'; note: string } | null;
}
export interface Outcome { id: string; objective: string; requirements: OutcomeRequirement[]; openWork: number }

export interface Criterion { id: string; description: string; oracleState: OracleState | null }
export interface CheckResult { criterionId: string; passed: boolean; exitCode: number | null }
export interface Receipt { operationId: string; contractRevision: number; contractDigest: string; todoId: string | null; results: CheckResult[] }

/** Checks the owner configured. Absent when only the default outcome requirements exist. */
export interface Checks {
  revision: number;
  digest: string;
  objective: string;
  status: AcceptanceStatus;
  scope: 'goal' | 'all_advancement' | 'selected_work' | null;
  criteria: Criterion[];
  receipt: Receipt | null;
}

export interface Contract {
  lifecycleState: string | null;
  outcomes: Outcome[];
  checks: Checks | null;
  acceptanceTree?: AcceptanceTreeView;
}

export interface GateNodeView {
  id: string;
  title: string;
  tier: 'default_on' | 'auto_escalated' | 'owner_gated';
  verdict: 'unverified' | 'passed' | 'failed';
  thresholdLabel: string | null;
  counterexampleRef: string | null;
  sealedHoldout: boolean;
  externalPackId: string | null;
  addedBy: 'cold_start' | 'agent_tightening' | 'owner';
  hasCheckArgv?: boolean;
}

export const PAIRED_ABBA_VARIANCE_THRESHOLD = 0.01;

export interface MetricPointView {
  turnIndex: number;
  candidateRef: string;
  value: number;
  status: 'promoted' | 'regressed' | 'diagnostic_only';
  runnerStrategy: 'single_shot' | 'paired_abba';
  recordedAt: string;
  failingGateIds: string[];
  basisDigest?: string | null;
  relativeVariance?: number | null;
}

export interface MetricNodeView {
  id: string;
  title: string;
  metric: string;
  unit: string;
  higherIsBetter: boolean;
  theoreticalBound?: number | null;
  primary: boolean;
  runnerStrategy: 'single_shot' | 'paired_abba';
  sealedHoldout: boolean;
  baselineValue: number | null;
  bestValue: number | null;
  bestBasisDigest?: string | null;
  historicalBestValue?: number | null;
  historicalBestCandidateRef?: string | null;
  windowStartBestValue?: number | null;
  bestCandidateRef: string | null;
  l4Escalated: boolean;
  history: MetricPointView[];
  supersededRevisionCount?: number;
  hasMeasureArgv?: boolean;
}

export interface TurnGuidanceView {
  kind:
    | 'blocked_m1_prerequisite'
    | 'noise_limited_micro_gains'
    | 'stalled_l4_branching'
    | 'awaiting_owner_gate';
  recommendedAction: string;
  selectedMetricId?: string | null;
  failingGateIds: string[];
  bestCandidateRef: string | null;
  probeCandidateRef?: string | null;
  deadEndExclusions?: string[];
  budgetFeasibilityStatus?: string | null;
  remainingWorkWindowMinutes?: number | null;
  switchMechanismDisposition?: string | null;
  boundedProbeStatus?: string | null;
  boundedProbeDisposition?: string | null;
  reversibleProbeFeasible?: boolean | null;
  plateauReason?: 'step_decay_or_non_advancing' | 'token_roi_collapsed' | null;
}

export interface OwnerGateView {
  gateId: string;
  requestedBy: string;
  requestedAt: string;
  reason: string;
  violations: Array<{ code: string; subject: string; detail: string }>;
}

export interface AcceptanceTreeView {
  revision: number;
  objective: string;
  firstScreenMode: 'climbing_curve' | 'compact_gates';
  activeTier: 'default_on' | 'auto_escalated' | 'owner_gated';
  pairedAbbaActive: boolean;
  outOfTreeSealActive: boolean;
  l4BranchingActive: boolean;
  milestoneStatus: string;
  gates: GateNodeView[];
  metrics: MetricNodeView[];
  pendingOwnerGate: OwnerGateView | null;
  turnGuidance?: TurnGuidanceView | null;
}

export interface Gap { reason: string | null; resolutionHint: string | null; evidenceRequired: string | null; owner: string | null; failedChecks: number }
export interface Guard { reason: string | null; evidenceRequired: string | null; scope: string | null; todoId: string | null }
export interface Observation {
  goalId: string;
  coverage: 'partial' | 'unavailable';
  missingSources: string[];
  truncated: boolean;
  gaps: Gap[];
  guards: Guard[];
  nextAction: string | null;
  historicalCount: number;
  contract: Contract | null;
}

export interface MountedSuiteView {
  id: string;
  domain: string;
  path: string;
  sha256Short: string | null;
  lines: number | null;
  sha256Verified: boolean;
}

export interface MountedPackView {
  packId: string;
  repository: string | null;
  tiers: string[];
  accessMode: string | null;
  mountStatus: string;
  gitHead: string | null;
  manifestSha256: string | null;
  description: string | null;
  suiteCount: number;
  verifiedSuiteCount: number;
  boundGateId: string | null;
  boundGateVerdict: 'unverified' | 'passed' | 'failed' | null;
  suites: MountedSuiteView[];
}

export interface MountedVerifyTreeView {
  publicPack: MountedPackView | null;
  externalPacks: MountedPackView[];
  totalExternalPacks: number;
  totalExternalSuites: number;
  unboundExternalPackIds: string[];
}

export interface Readback {
  goalId: string;
  providerRevision: string;
  contract: Contract | null;
  mountedVerifyTree?: MountedVerifyTreeView | null;
}

const record = (v: unknown): Record<string, unknown> => (typeof v === 'object' && v !== null && !Array.isArray(v) ? v as Record<string, unknown> : {});
const list = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);
const text = (v: unknown): string | null => (typeof v === 'string' && v.trim() ? v : null);
const STATUSES: AcceptanceStatus[] = ['unverified', 'stale', 'failed', 'partial', 'accepted', 'held'];
const status = (v: unknown): AcceptanceStatus => STATUSES.includes(v as AcceptanceStatus) ? v as AcceptanceStatus : 'unverified';

function parseOutcomes(raw: unknown): Outcome[] {
  return list(record(raw).outcomes).map(o => {
    const outcome = record(o);
    return {
      id: String(outcome.id ?? ''),
      objective: text(outcome.objective) ?? '',
      requirements: list(outcome.requirements).map(r => {
        const req = record(r), review = record(req.agent_review);
        const c = review.conclusion;
        const conclusion: 'met' | 'unmet' | 'uncertain' | null = c === 'met' || c === 'unmet' || c === 'uncertain' ? c : null;
        return {
          id: String(req.id ?? ''), description: text(req.description) ?? '', status: status(req.status),
          review: conclusion ? { conclusion, note: text(review.note) ?? '' } : null,
        };
      }),
      openWork: list(outcome.work).filter(w => record(w).status !== 'done').length,
    };
  }).filter(o => o.id);
}

function parseAcceptanceTree(raw: unknown): AcceptanceTreeView | null {
  const tr = record(raw);
  if (tr.schema_version !== 'loopx_goal_acceptance_tree_v0') return null;
  const profile = record(tr.capability_profile);
  const gates: GateNodeView[] = list(tr.gates).map(item => {
    const g = record(item);
    const th = g.threshold ? record(g.threshold) : null;
    const thresholdLabel = th && typeof th.operator === 'string' && typeof th.value === 'number'
      ? `${th.operator} ${th.value}${typeof th.unit === 'string' && th.unit ? ` ${th.unit}` : ''}`
      : null;
    const verdict: GateNodeView['verdict'] = g.verdict === 'passed' || g.verdict === 'failed' ? g.verdict : 'unverified';
    const tier: GateNodeView['tier'] = g.tier === 'auto_escalated' || g.tier === 'owner_gated' ? g.tier : 'default_on';
    const addedBy: GateNodeView['addedBy'] = g.added_by === 'agent_tightening' || g.added_by === 'owner' ? g.added_by : 'cold_start';
    return {
      id: String(g.id ?? ''),
      title: text(g.title) ?? String(g.id ?? ''),
      tier,
      verdict,
      thresholdLabel,
      counterexampleRef: text(g.counterexample_ref),
      sealedHoldout: Boolean(text(g.sealed_holdout_ref)),
      externalPackId: text(g.external_pack_id),
      addedBy,
      hasCheckArgv: Array.isArray(g.check_argv) && g.check_argv.length > 0,
    };
  }).filter(g => Boolean(g.id));

  const metrics: MetricNodeView[] = list(tr.metrics).map(item => {
    const m = record(item);
    const ratchet = record(m.ratchet);
    const history: MetricPointView[] = list(m.history)
      .map(ptRaw => {
        const pt = record(ptRaw);
        if (typeof pt.value !== 'number' || !Number.isFinite(pt.value)) return null;
        const ptStatus = pt.status === 'promoted' || pt.status === 'diagnostic_only' ? pt.status : 'regressed';
        const relativeVariance =
          typeof pt.relative_variance === 'number' && Number.isFinite(pt.relative_variance) && pt.relative_variance >= 0
            ? pt.relative_variance
            : null;
        return {
          turnIndex: typeof pt.turn_index === 'number' ? pt.turn_index : 0,
          candidateRef: text(pt.candidate_ref) ?? 'candidate',
          value: pt.value,
          status: ptStatus,
          runnerStrategy: pt.runner_strategy === 'paired_abba' ? 'paired_abba' : 'single_shot',
          recordedAt: text(pt.recorded_at) ?? '',
          failingGateIds: list(pt.failing_gate_ids).filter((id): id is string => typeof id === 'string'),
          basisDigest: text(pt.basis_digest),
          relativeVariance,
        } as MetricPointView;
      })
      .filter((pt): pt is MetricPointView => pt !== null);

    return {
      id: String(m.id ?? ''),
      title: text(m.title) ?? String(m.metric ?? m.id ?? ''),
      metric: text(m.metric) ?? String(m.id ?? ''),
      unit: typeof m.unit === 'string' ? m.unit : '',
      higherIsBetter: m.higher_is_better === true,
      theoreticalBound:
        typeof m.theoretical_bound === 'number' && Number.isFinite(m.theoretical_bound)
          ? m.theoretical_bound
          : null,
      primary: m.primary !== false,
      runnerStrategy: (m.runner_strategy === 'paired_abba' ? 'paired_abba' : 'single_shot') as MetricNodeView['runnerStrategy'],
      sealedHoldout: Boolean(text(m.sealed_holdout_ref)),
      baselineValue: typeof ratchet.baseline_value === 'number' && Number.isFinite(ratchet.baseline_value) ? ratchet.baseline_value : null,
      bestValue: typeof ratchet.best_value === 'number' && Number.isFinite(ratchet.best_value) ? ratchet.best_value : null,
      bestBasisDigest: text(ratchet.best_basis_digest),
      historicalBestValue:
        typeof ratchet.historical_best_value === 'number' && Number.isFinite(ratchet.historical_best_value)
          ? ratchet.historical_best_value
          : null,
      historicalBestCandidateRef: text(ratchet.historical_best_candidate_ref),
      windowStartBestValue:
        typeof ratchet.window_start_best_value === 'number' && Number.isFinite(ratchet.window_start_best_value)
          ? ratchet.window_start_best_value
          : null,
      bestCandidateRef: text(ratchet.best_candidate_ref),
      l4Escalated: ratchet.l4_counterfactual_escalated === true,
      history,
      supersededRevisionCount: list(m.superseded_revisions).length,
      hasMeasureArgv: Array.isArray(m.measure_argv) && m.measure_argv.length > 0,
    };
  }).filter(m => Boolean(m.id));

  let pendingOwnerGate: OwnerGateView | null = null;
  if (tr.pending_owner_gate && typeof tr.pending_owner_gate === 'object') {
    const pog = record(tr.pending_owner_gate);
    if (text(pog.gate_id)) {
      pendingOwnerGate = {
        gateId: String(pog.gate_id),
        requestedBy: text(pog.requested_by_agent_id) ?? 'agent',
        requestedAt: text(pog.requested_at) ?? '',
        reason: text(pog.reason) ?? '',
        violations: list(pog.violations).map(v => {
          const vr = record(v);
          return {
            code: text(vr.code) ?? 'relaxation',
            subject: text(vr.subject) ?? '',
            detail: text(vr.detail) ?? '',
          };
        }),
      };
    }
  }

  let turnGuidance: TurnGuidanceView | null = null;
  if (tr.turn_guidance && typeof tr.turn_guidance === 'object') {
    const tg = record(tr.turn_guidance);
    const kind = tg.kind;
    if (
      kind === 'blocked_m1_prerequisite' ||
      kind === 'noise_limited_micro_gains' ||
      kind === 'stalled_l4_branching' ||
      kind === 'awaiting_owner_gate'
    ) {
      const stalled = list(tg.stalled_metrics).map(record);
      const noiseLimited = list(tg.noise_limited_metrics).map(record);
      const rawRecommendedAction = text(tg.recommended_action) ?? '';
      const resolveRowBudgetAction = (
        bfObj: Record<string, unknown>,
        fallbackAction: string | null,
      ): string => {
        const bfRec = text(bfObj.recommended_action);
        if (
          bfRec === 'branch_counterfactual_architecture_from_best_checkpoint' ||
          bfRec === 'probe_counterfactual_mechanism_before_switching' ||
          bfRec === 'retain_verified_checkpoint_budget_exhausted'
        ) {
          return bfRec;
        }
        const st = text(bfObj.status);
        const swDisp = text(bfObj.switch_mechanism_disposition);
        const pbDisp = text(bfObj.bounded_probe_disposition);
        const revProbe = typeof bfObj.reversible_probe_feasible === 'boolean' ? bfObj.reversible_probe_feasible : null;
        if (swDisp === 'probe_then_decide') {
          return 'probe_counterfactual_mechanism_before_switching';
        }
        const infeasible =
          st === 'deadline_infeasible' || st === 'token_infeasible' || st === 'eval_slot_infeasible';
        const probeViable =
          pbDisp === 'probe_then_decide' ||
          pbDisp === 'viable_direct_continuation' ||
          pbDisp === 'upside_tail_only' ||
          revProbe === true;
        if (swDisp === 'reject_infeasible' || swDisp === 'dominated_by_baseline' || infeasible) {
          return probeViable
            ? 'probe_counterfactual_mechanism_before_switching'
            : 'retain_verified_checkpoint_budget_exhausted';
        }
        if (
          fallbackAction === 'probe_counterfactual_mechanism_before_switching' ||
          fallbackAction === 'retain_verified_checkpoint_budget_exhausted'
        ) {
          return fallbackAction;
        }
        return 'branch_counterfactual_architecture_from_best_checkpoint';
      };
      const actionRank = (act: string): number =>
        act === 'branch_counterfactual_architecture_from_best_checkpoint'
          ? 0
          : act === 'probe_counterfactual_mechanism_before_switching'
            ? 1
            : 2;
      const feasRank = (bfObj: Record<string, unknown>): number => {
        const st = text(bfObj.status);
        const pst = text(bfObj.bounded_probe_status);
        if (st === 'feasible') return 0;
        if (st === 'feasible_with_unknown_bounds') return 1;
        if (st === 'unknown_budget_bounds') return 2;
        if (pst === 'feasible') return 3;
        if (pst === 'feasible_with_unknown_bounds') return 4;
        return 5;
      };
      let selectedStalled: Record<string, unknown> | undefined = stalled[0];
      let recommendedAction = rawRecommendedAction;
      if (kind === 'stalled_l4_branching') {
        if (stalled.length > 0) {
          const scored = stalled.map((row, idx) => {
            const rowBf = record(row.budget_feasibility);
            const act = resolveRowBudgetAction(rowBf, stalled.length === 1 ? rawRecommendedAction : null);
            return {
              row,
              act,
              aRank: actionRank(act),
              pRank: row.primary === true ? 0 : 1,
              fRank: feasRank(rowBf),
              idKey: text(row.id) ?? `~${String(idx).padStart(4, '0')}`,
            };
          });
          scored.sort((a, b) =>
            a.aRank !== b.aRank
              ? a.aRank - b.aRank
              : a.pRank !== b.pRank
                ? a.pRank - b.pRank
                : a.fRank !== b.fRank
                  ? a.fRank - b.fRank
                  : a.idKey < b.idKey
                    ? -1
                    : a.idKey > b.idKey
                      ? 1
                      : 0,
          );
          const bestAction = scored[0]!.act;
          const explicitSelectedId = text(tg.selected_metric_id);
          const matchedExplicit = explicitSelectedId
            ? scored.find(item => text(item.row.id) === explicitSelectedId && item.act === bestAction)
            : undefined;
          const winner = matchedExplicit ?? scored[0]!;
          selectedStalled = winner.row;
          recommendedAction = winner.act;
        } else {
          recommendedAction =
            rawRecommendedAction || 'branch_counterfactual_architecture_from_best_checkpoint';
        }
      }
      const deadEndExclusions = selectedStalled
        ? list(selectedStalled.dead_end_exclusions)
            .map(item => text(item))
            .filter((item): item is string => Boolean(item))
        : [];
      const bf = selectedStalled ? record(selectedStalled.budget_feasibility) : {};
      const bfStatus = text(bf.status);
      const remainingWorkWindowMinutes =
        typeof bf.remaining_work_window_minutes === 'number' && Number.isFinite(bf.remaining_work_window_minutes)
          ? bf.remaining_work_window_minutes
          : null;
      const switchMechanismDisposition = text(bf.switch_mechanism_disposition);
      const boundedProbeStatus = text(bf.bounded_probe_status);
      const boundedProbeDisposition = text(bf.bounded_probe_disposition);
      const reversibleProbeFeasible =
        typeof bf.reversible_probe_feasible === 'boolean' ? bf.reversible_probe_feasible : null;
      const prRaw = selectedStalled?.plateau_reason;
      const plateauReason =
        prRaw === 'step_decay_or_non_advancing' || prRaw === 'token_roi_collapsed'
          ? prRaw
          : null;
      turnGuidance = {
        kind,
        recommendedAction,
        selectedMetricId: selectedStalled ? text(selectedStalled.id) : text(tg.selected_metric_id),
        failingGateIds: list(tg.failing_gates)
          .map(item => text(record(item).id))
          .filter((id): id is string => Boolean(id)),
        bestCandidateRef: selectedStalled ? text(selectedStalled.best_candidate_ref) : null,
        probeCandidateRef: noiseLimited.length > 0 ? text(noiseLimited[0]!.probe_candidate_ref) : null,
        deadEndExclusions,
        budgetFeasibilityStatus: bfStatus,
        remainingWorkWindowMinutes,
        switchMechanismDisposition,
        boundedProbeStatus,
        boundedProbeDisposition,
        reversibleProbeFeasible,
        plateauReason,
      };
    }
  }

  return {
    revision: typeof tr.revision === 'number' ? tr.revision : 1,
    objective: text(tr.objective) ?? '',
    firstScreenMode: metrics.length > 0 || profile.first_screen_mode === 'climbing_curve' ? 'climbing_curve' : 'compact_gates',
    activeTier: profile.active_tier === 'owner_gated' || profile.active_tier === 'auto_escalated' ? profile.active_tier : 'default_on',
    pairedAbbaActive: profile.paired_abba_active === true,
    outOfTreeSealActive: profile.out_of_tree_seal_active === true,
    l4BranchingActive: profile.l4_stall_branching_active === true,
    milestoneStatus: text(tr.milestone_status) ?? 'cold_start_ready',
    gates,
    metrics,
    pendingOwnerGate,
    turnGuidance,
  };
}

/** Unified AcceptanceTree read model: prefers native `acceptance_tree` and seamlessly projects legacy checks/outcomes into compact `GateNodeView`s so UI renders a single unified model. */
export function resolveAcceptanceTreeView(contract: Contract | null | undefined): AcceptanceTreeView | null {
  if (!contract) return null;
  if (contract.acceptanceTree) return contract.acceptanceTree;
  const gates: GateNodeView[] = [];
  const seen = new Set<string>();
  if (contract.checks) {
    for (const c of criterionStates(contract.checks)) {
      seen.add(c.id);
      gates.push({
        id: c.id,
        title: c.description || c.id,
        tier: 'default_on',
        verdict: c.state === 'accepted' ? 'passed' : c.state === 'failed' ? 'failed' : 'unverified',
        thresholdLabel: null,
        counterexampleRef: null,
        sealedHoldout: false,
        externalPackId: null,
        addedBy: 'owner',
      });
    }
  }
  for (const out of contract.outcomes) {
    for (const req of out.requirements) {
      if (seen.has(req.id)) continue;
      seen.add(req.id);
      gates.push({
        id: req.id,
        title: req.description || req.id,
        tier: 'default_on',
        verdict: req.status === 'accepted' ? 'passed' : req.status === 'failed' ? 'failed' : 'unverified',
        thresholdLabel: null,
        counterexampleRef: null,
        sealedHoldout: false,
        externalPackId: null,
        addedBy: 'cold_start',
      });
    }
  }
  if (gates.length === 0) return null;
  return {
    revision: contract.checks?.revision ?? 1,
    objective: contract.checks?.objective ?? contract.outcomes[0]?.objective ?? '',
    firstScreenMode: 'compact_gates',
    activeTier: 'default_on',
    pairedAbbaActive: false,
    outOfTreeSealActive: false,
    l4BranchingActive: false,
    milestoneStatus: gates.every(g => g.verdict === 'passed') ? 'gates_verified' : 'cold_start_ready',
    gates,
    metrics: [],
    pendingOwnerGate: null,
  };
}

/** True when a Goal carries an `AcceptanceTree` (or pending `Owner Gate`) that should appear directly on the first screen; `{}` legacy Goals and non-Goal sessions return `false`. */
export function goalHasFirstScreenAcceptanceTree(
  goal: { goalId: string; acceptance?: Observation | null } | null | undefined,
  goalId?: string | null,
  liveTreeByGoalId?: ReadonlyMap<string, AcceptanceTreeView | null>,
): boolean {
  const targetGoalId = goalId ?? goal?.goalId ?? null;
  if (!targetGoalId) return false;
  if (liveTreeByGoalId?.has(targetGoalId) && (liveTreeByGoalId.get(targetGoalId) ?? null) !== null) {
    return true;
  }
  const obs = goal?.acceptance?.goalId === targetGoalId ? goal.acceptance : null;
  if (obs?.contract && resolveAcceptanceTreeView(obs.contract) !== null) return true;
  if (obs?.guards.some(g => g.scope === 'acceptance_tree:owner_gate')) return true;
  return false;
}

/**
 * Resolves whether a desktop conversation overview dock should be open:
 * - auto-opens on desktop when the selected bound Goal has an `AcceptanceTree` / `Owner Gate` (`autoEligible`)
 *   without mutating the global `storedOpen` preference for ordinary chats or `{}` legacy Goals;
 * - respects a manual collapse on `threadKey` (`dismissedKeys`) for the rest of the session until explicitly reopened.
 */
export function resolveThreadOverviewOpenState(opts: {
  storedOpen: boolean;
  autoEligible: boolean;
  threadKey: string | null;
  dismissedKeys: ReadonlySet<string>;
}): boolean {
  if (opts.threadKey !== null && opts.dismissedKeys.has(opts.threadKey)) {
    return false;
  }
  return opts.storedOpen || (opts.autoEligible && opts.threadKey !== null);
}

/** The contract as the owner supplies it; `{}` (nothing declared) is a contract with nothing in it, not an error. */
export function parseContract(raw: unknown): Contract | null {
  if (typeof raw !== 'object' || raw === null || Array.isArray(raw)) return null;
  const c = record(raw);
  const outcomes = parseOutcomes(c.outcome_requirements);
  const acceptanceTree = parseAcceptanceTree(c.acceptance_tree);
  let checks: Checks | null = null;
  if (Array.isArray(c.criteria)) {
    const v = record(c.verification);
    const scope = record(c.scope).kind;
    checks = {
      revision: Number(c.revision ?? 0), digest: String(c.digest ?? ''), objective: text(c.objective) ?? '', status: status(c.status),
      scope: scope === 'goal' || scope === 'all_advancement' || scope === 'selected_work' ? scope : null,
      criteria: c.criteria.map(item => {
        const crit = record(item), oracle = record(crit.oracle);
        return { id: String(crit.id ?? ''), description: text(crit.description) ?? '', oracleState: typeof oracle.state === 'string' ? oracle.state as OracleState : null };
      }),
      receipt: typeof v.operation_id === 'string' ? {
        operationId: v.operation_id, contractRevision: Number(v.contract_revision ?? 0), contractDigest: String(v.contract_digest ?? ''),
        todoId: text(v.todo_id),
        results: list(v.results).map(r => { const x = record(r); return { criterionId: String(x.criterion_id ?? ''), passed: x.passed === true, exitCode: typeof x.exit_code === 'number' ? x.exit_code : null }; }),
      } : null,
    };
  }
  return {
    lifecycleState: text(c.lifecycle_state),
    outcomes,
    checks,
    ...(acceptanceTree ? { acceptanceTree } : {}),
  };
}

export function parseObservation(raw: unknown): Observation | null {
  const o = record(raw);
  if (o.schema_version !== 'goal_acceptance_observation_projection_v0' || typeof o.goal_id !== 'string') return null;
  return {
    goalId: o.goal_id,
    coverage: o.coverage === 'unavailable' ? 'unavailable' : 'partial',
    missingSources: list(o.missing_sources).filter((s): s is string => typeof s === 'string'),
    truncated: o.truncated === true,
    gaps: list(o.acceptance_gaps).map(g => {
      const gap = record(g), parts = record(gap.component_checks);
      return { reason: text(gap.reason), resolutionHint: text(gap.resolution_hint), evidenceRequired: text(gap.evidence_required), owner: text(gap.owner), failedChecks: Object.values(parts).filter(v => v === false).length };
    }),
    guards: list(o.guards).map(g => { const x = record(g); return { reason: text(x.reason), evidenceRequired: text(x.evidence_required), scope: text(x.decision_scope), todoId: text(x.todo_id) }; }),
    nextAction: text(o.next_action),
    historicalCount: list(o.historical_progress).length,
    contract: parseContract(o.goal_acceptance_contract),
  };
}

/**
 * One criterion's state from the last receipt. A receipt only counts for the contract revision it ran against;
 * a check run against one task is partial, a stale or failed oracle overrides a pass.
 */
export function criterionStates(checks: Checks): Array<Criterion & { state: AcceptanceStatus }> {
  const receipt = checks.receipt;
  const same = receipt?.contractRevision === checks.revision && receipt.contractDigest === checks.digest;
  const results = new Map(receipt?.results.map(r => [r.criterionId, r.passed]));
  return checks.criteria.map(c => {
    let state: AcceptanceStatus = 'unverified';
    if (checks.status === 'held') state = 'held';
    else if (checks.status !== 'unverified' && receipt && results.has(c.id)) {
      if (checks.status === 'stale' || !same) state = 'stale';
      else if (results.get(c.id) === false) state = 'failed';
      else if (receipt.todoId !== null || checks.status === 'partial') state = 'partial';
      else state = 'accepted';
    }
    if ((state === 'accepted' || state === 'partial') && c.oracleState) {
      if (c.oracleState === 'stale') state = 'stale';
      else if (c.oracleState === 'failed') state = 'failed';
      else if (c.oracleState !== 'current') state = 'unverified';
    }
    return { ...c, state };
  });
}

/** What to say about the checks as a whole: an "accepted" that has gone stale or failed underneath is not accepted. */
export function displayStatus(checks: Checks): AcceptanceStatus {
  if (checks.status !== 'accepted' && checks.status !== 'partial') return checks.status;
  const states = criterionStates(checks).map(c => c.state);
  if (states.includes('failed')) return 'failed';
  if (states.includes('stale')) return 'stale';
  if (states.includes('unverified')) return 'unverified';
  return checks.status;
}

// ---------------------------------------------------------------- the core

async function call<T>(token: string | undefined, path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch(loopxApiPath(path), {
    ...init,
    headers: { Authorization: `Bearer ${token ?? ''}`, ...(init.body ? { 'Content-Type': 'application/json' } : {}) },
  });
  const json = await res.json().catch(() => ({})) as Record<string, unknown>;
  if (!res.ok) throw new ActionError(res.status, typeof json.error_code === 'string' ? json.error_code : `http_${res.status}`, typeof json.error === 'string' ? json.error : `HTTP ${res.status}`);
  return json as T;
}

const ACCEPTANCE = '/api/loopx/api/chat/goal-acceptance';

function parseMountedSuites(raw: unknown): MountedSuiteView[] {
  return list(raw)
    .map(item => {
      const s = record(item);
      const id = text(s.id);
      if (!id) return null;
      return {
        id,
        domain: text(s.domain) ?? 'general',
        path: text(s.path) ?? id,
        sha256Short: text(s.sha256_short),
        lines: typeof s.lines === 'number' && Number.isFinite(s.lines) ? s.lines : null,
        sha256Verified: s.sha256_verified === true,
      } satisfies MountedSuiteView;
    })
    .filter((s): s is MountedSuiteView => s !== null);
}

export function parseMountedVerifyTree(raw: unknown): MountedVerifyTreeView | null {
  const m = record(raw);
  if (m.schema_version !== 'mounted_verify_tree_explorer_v0') return null;
  let publicPack: MountedPackView | null = null;
  if (m.public_pack && typeof m.public_pack === 'object') {
    const pp = record(m.public_pack);
    const suites = parseMountedSuites(pp.suites);
    if (text(pp.pack_id)) {
      publicPack = {
        packId: String(pp.pack_id),
        repository: null,
        tiers: [text(pp.tier) ?? 'L0_L1_public'],
        accessMode: 'public',
        mountStatus: 'mounted_verified',
        gitHead: null,
        manifestSha256: null,
        description: null,
        suiteCount: typeof pp.suite_count === 'number' ? pp.suite_count : suites.length,
        verifiedSuiteCount: typeof pp.verified_suite_count === 'number' ? pp.verified_suite_count : suites.length,
        boundGateId: null,
        boundGateVerdict: null,
        suites,
      };
    }
  }
  const externalPacks: MountedPackView[] = list(m.external_packs)
    .map(item => {
      const ep = record(item);
      const packId = text(ep.pack_id);
      if (!packId) return null;
      const suites = parseMountedSuites(ep.suites);
      const bv = ep.bound_gate_verdict;
      const boundGateVerdict: MountedPackView['boundGateVerdict'] =
        bv === 'passed' || bv === 'failed' || bv === 'unverified' ? bv : null;
      return {
        packId,
        repository: text(ep.repository),
        tiers: list(ep.tiers).filter((t): t is string => typeof t === 'string'),
        accessMode: text(ep.access_mode),
        mountStatus: text(ep.mount_status) ?? 'missing_checkout',
        gitHead: text(ep.git_head),
        manifestSha256: text(ep.manifest_sha256),
        description: text(ep.description),
        suiteCount: typeof ep.suite_count === 'number' ? ep.suite_count : suites.length,
        verifiedSuiteCount: typeof ep.verified_suite_count === 'number' ? ep.verified_suite_count : 0,
        boundGateId: text(ep.bound_gate_id),
        boundGateVerdict,
        suites,
      } satisfies MountedPackView;
    })
    .filter((p): p is MountedPackView => p !== null);
  if (!publicPack && externalPacks.length === 0) return null;
  return {
    publicPack,
    externalPacks,
    totalExternalPacks: typeof m.total_external_packs === 'number' ? m.total_external_packs : externalPacks.length,
    totalExternalSuites: typeof m.total_external_suites === 'number' ? m.total_external_suites : externalPacks.reduce((acc, p) => acc + p.suiteCount, 0),
    unboundExternalPackIds: list(m.unbound_external_pack_ids).filter((id): id is string => typeof id === 'string'),
  };
}

function parseReadback(goalId: string, raw: Record<string, unknown>): Readback {
  if (raw.ok !== true || typeof raw.provider_revision !== 'string' || raw.goal_id !== goalId) throw new ActionError(502, 'acceptance_source_changed', 'Acceptance answered for another Goal');
  const mountedVerifyTree = parseMountedVerifyTree(raw.mounted_verify_tree);
  return {
    goalId,
    providerRevision: raw.provider_revision,
    contract: parseContract(raw.goal_acceptance_contract),
    ...(mountedVerifyTree ? { mountedVerifyTree } : {}),
  };
}

export const readAcceptance = (token: string | undefined, goalId: string, signal?: AbortSignal): Promise<Readback> =>
  call<Record<string, unknown>>(token, `${ACCEPTANCE}?goal_id=${encodeURIComponent(goalId)}`, { signal }).then(raw => parseReadback(goalId, raw));

export type AcceptanceOperation = 'verify' | 'clear-checks';

/** Run the owner's checks (on this machine) or remove the check configuration. The revision is the one just read; a changed source is refused. */
export const operateAcceptance = (token: string | undefined, goalId: string, action: AcceptanceOperation, providerRevision: string): Promise<Readback> =>
  call<Record<string, unknown>>(token, ACCEPTANCE, {
    method: 'POST',
    body: JSON.stringify({
      goal_id: goalId, action, expected_provider_revision: providerRevision,
      ...(action === 'verify' ? {} : { operation_id: `acceptance-ui:${crypto.randomUUID?.() ?? `${Date.now()}-${Math.random()}`}` }),
    }),
  }).then(raw => parseReadback(goalId, raw));

/** Owner-only adjudication of an Agent's blocked AcceptanceTree relaxation/redefinition request. */
export const resolveTreeOwnerGate = (
  token: string | undefined,
  goalId: string,
  decision: 'approve' | 'reject',
  providerRevision: string,
): Promise<Readback> =>
  call<Record<string, unknown>>(token, ACCEPTANCE, {
    method: 'POST',
    body: JSON.stringify({
      goal_id: goalId,
      action: 'resolve-tree-gate',
      expected_provider_revision: providerRevision,
      operation_id: `acceptance-tree-gate:${decision}:${crypto.randomUUID?.() ?? `${Date.now()}-${Math.random()}`}`,
      document: { decision },
    }),
  }).then(raw => parseReadback(goalId, raw));

/** Owner-only action binding all locally mounted external L2/L3 VerifyTree packs as Tier-3 GateNodes on this Goal's AcceptanceTree. */
export const bindMountedVerifyTreePacks = (
  token: string | undefined,
  goalId: string,
  providerRevision: string,
): Promise<Readback> =>
  call<Record<string, unknown>>(token, ACCEPTANCE, {
    method: 'POST',
    body: JSON.stringify({
      goal_id: goalId,
      action: 'bind-mounted-packs',
      expected_provider_revision: providerRevision,
      operation_id: `acceptance-bind-packs:${crypto.randomUUID?.() ?? `${Date.now()}-${Math.random()}`}`,
    }),
  }).then(raw => parseReadback(goalId, raw));

/** Owner or authenticated caller initializes a deterministic zero-regex AcceptanceTree skeleton (or structured nodes). */
export const bootstrapGoalAcceptanceTree = (
  token: string | undefined,
  goalId: string,
  providerRevision: string,
  document: Record<string, unknown> = {},
): Promise<Readback> =>
  call<Record<string, unknown>>(token, ACCEPTANCE, {
    method: 'POST',
    body: JSON.stringify({
      goal_id: goalId,
      action: 'bootstrap-tree',
      expected_provider_revision: providerRevision,
      operation_id: `acceptance-bootstrap-tree:${crypto.randomUUID?.() ?? `${Date.now()}-${Math.random()}`}`,
      document,
    }),
  }).then(raw => parseReadback(goalId, raw));

/** Execute the Goal's AcceptanceTree leaves (`check_argv`, `measure_argv` with auto-ABBA escalation, and optional mounted external packs). */
export const runGoalAcceptanceTree = (
  token: string | undefined,
  goalId: string,
  providerRevision: string,
  options: { run_mounted_packs?: boolean; pack_ids?: string[] } = {},
): Promise<Readback> =>
  call<Record<string, unknown>>(token, ACCEPTANCE, {
    method: 'POST',
    body: JSON.stringify({
      goal_id: goalId,
      action: 'run-tree',
      expected_provider_revision: providerRevision,
      operation_id: `acceptance-run-tree:${crypto.randomUUID?.() ?? `${Date.now()}-${Math.random()}`}`,
      document: options,
    }),
  }).then(raw => parseReadback(goalId, raw));

/** A check plan an agent prepared: nothing runs until the person applies it. */
export interface PreparedPlan {
  proposalId: string;
  objective: string;
  scope: 'goal' | 'all_advancement' | 'selected_work' | null;
  selectedTasks: number;
  criteria: Array<{ id: string; description: string; command: string; outputs: string[] }>;
}

/** The newest applicable `goal.acceptance.check` proposal for this Goal. Two with the same creation time are ambiguous and count as none. */
export function pickPreparedPlan(proposals: unknown[], goalId: string): PreparedPlan | null {
  const own = proposals.map(record).filter(p => p.action_kind === 'goal.acceptance.check'
    && record(p.context).kind === 'goal' && record(p.context).goal_id === goalId && record(p.normalized_parameters).goal_id === goalId)
    .sort((a, b) => String(b.created_at ?? '').localeCompare(String(a.created_at ?? '')));
  const p = own[0];
  if (!p || (own[1] && own[1].created_at === p.created_at)) return null;
  if (p.permission_classification !== 'local_command_execution' || !['preview_ready', 'deferred'].includes(String(p.status))
    || p.gate || p.error || !list(p.available_transitions).includes('apply')) return null;
  const params = record(p.normalized_parameters);
  const given = record(params.document);
  const doc = given.outcome_id === undefined ? given : record(params.resolved_document);
  const criteria = list(doc.criteria).map(c => {
    const crit = record(c);
    return {
      id: String(crit.id ?? ''), description: text(crit.description) ?? '',
      command: list(crit.validation_argv).map(a => JSON.stringify(String(a))).join(' '),
      outputs: list(record(crit.oracle).output_refs).filter((r): r is string => typeof r === 'string'),
    };
  });
  const objective = text(doc.objective);
  if (!objective || !criteria.length || criteria.some(c => !c.command)) return null;
  const scope = record(doc.scope);
  return {
    proposalId: String(p.proposal_id), objective,
    scope: scope.kind === 'goal' || scope.kind === 'all_advancement' || scope.kind === 'selected_work' ? scope.kind : null,
    selectedTasks: list(scope.todo_ids).length, criteria,
  };
}

export const readPreparedPlan = (token: string | undefined, goalId: string, signal?: AbortSignal): Promise<PreparedPlan | null> =>
  call<{ proposals?: unknown[] }>(token, `/api/loopx/api/actions?goal_id=${encodeURIComponent(goalId)}`, { signal }).then(r => pickPreparedPlan(r.proposals ?? [], goalId));

/** Adopt the plan and run its checks: the core saves it, then verifies. Anything but "applied" is an error. */
export async function adoptPlan(token: string | undefined, proposalId: string): Promise<void> {
  const r = await call<{ proposal?: { status?: string } }>(token, `/api/loopx/api/actions/${encodeURIComponent(proposalId)}/apply`, { method: 'POST', body: '{}' });
  if (r.proposal?.status !== 'applied') throw new ActionError(409, 'plan_changed', 'The prepared plan changed');
}
