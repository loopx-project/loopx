/** Pure Core readback shared by the native acceptance page and the bounded Goal surface. */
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
  verifiedCandidateRef?: string | null;
  verifiedBasisDigest?: string | null;
  observedBasisDigest?: string | null;
  verifiedAt?: string | null;
}

export interface GateCandidateScopeSummary {
  passedCount: number;
  missingCandidateCount: number;
  candidateRefs: string[];
  hasBasisMismatch: boolean;
  hasCandidateMismatch: boolean;
}

function normalizeCandidateToken(raw: string | null | undefined): string | null {
  if (!raw) return null;
  const trimmed = raw.trim().replace(/^git:/i, '').trim();
  return trimmed || null;
}

export function gateVerificationMismatch(
  gate: Pick<GateNodeView, 'verdict' | 'verifiedCandidateRef' | 'verifiedBasisDigest' | 'observedBasisDigest'>,
  currentCandidateRef?: string | null,
): { basisMismatch: boolean; candidateMismatch: boolean } {
  const basisMismatch = Boolean(
    gate.verifiedBasisDigest
    && gate.observedBasisDigest
    && gate.verifiedBasisDigest !== gate.observedBasisDigest,
  );
  const verified = normalizeCandidateToken(gate.verifiedCandidateRef);
  const current = normalizeCandidateToken(currentCandidateRef);
  const candidateMismatch = Boolean(
    gate.verdict === 'passed'
    && verified
    && current
    && verified !== current
    && !current.startsWith(verified)
    && !verified.startsWith(current),
  );
  return { basisMismatch, candidateMismatch };
}

export function summarizeGateCandidateScope(
  gates: readonly GateNodeView[],
  currentCandidateRef?: string | null,
): GateCandidateScopeSummary {
  const refs: string[] = [];
  const seen = new Set<string>();
  let passedCount = 0;
  let missingCandidateCount = 0;
  let hasBasisMismatch = false;
  let hasCandidateMismatch = false;
  for (const gate of gates) {
    if (gate.verdict !== 'passed') continue;
    passedCount += 1;
    const ref = normalizeCandidateToken(gate.verifiedCandidateRef);
    if (!ref) missingCandidateCount += 1;
    else if (!seen.has(ref)) {
      seen.add(ref);
      refs.push(ref);
    }
    const mismatch = gateVerificationMismatch(gate, currentCandidateRef);
    if (mismatch.basisMismatch) hasBasisMismatch = true;
    if (mismatch.candidateMismatch) hasCandidateMismatch = true;
  }
  return { passedCount, missingCandidateCount, candidateRefs: refs, hasBasisMismatch, hasCandidateMismatch };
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

const record = (v: unknown): Record<string, unknown> => (typeof v === 'object' && v !== null && !Array.isArray(v) ? v as Record<string, unknown> : {});
const list = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);
const count = (v: unknown, fallback: number): number => typeof v === 'number' && Number.isSafeInteger(v) && v >= 0 ? v : fallback;
const nonBlank = (v: unknown): string | null => (typeof v === 'string' && v.trim() ? v : null);

export interface TreeReader {
  text(value: unknown): string | null;
  list(value: unknown, field?: 'gates' | 'metrics' | 'history' | 'packs' | 'suites'): unknown[];
}
const fullTree: TreeReader = { text: nonBlank, list };

export function parseAcceptanceTree(raw: unknown, { text, list }: TreeReader = fullTree): AcceptanceTreeView | null {
  const tr = record(raw);
  if (tr.schema_version !== 'loopx_goal_acceptance_tree_v0') return null;
  const profile = record(tr.capability_profile);
  const gates: GateNodeView[] = list(tr.gates, 'gates').map(item => {
    const g = record(item);
    const th = record(g.threshold);
    const operator = text(th.operator);
    const unit = text(th.unit);
    const thresholdLabel = operator && typeof th.value === 'number'
      ? `${operator} ${th.value}${unit ? ` ${unit}` : ''}`
      : null;
    const verdict: GateNodeView['verdict'] = g.verdict === 'passed' || g.verdict === 'failed' ? g.verdict : 'unverified';
    const tier: GateNodeView['tier'] = g.tier === 'auto_escalated' || g.tier === 'owner_gated' ? g.tier : 'default_on';
    const addedBy: GateNodeView['addedBy'] = g.added_by === 'agent_tightening' || g.added_by === 'owner' ? g.added_by : 'cold_start';
    const verifiedCandidateRef = text(g.verified_candidate_ref);
    const verifiedBasisDigest = text(g.verified_basis_digest);
    const observedBasisDigest = text(g.observed_basis_digest);
    const verifiedAt = text(g.verified_at) ?? text(g.last_verified_at);
    return {
      id: text(g.id) ?? '',
      title: text(g.title) ?? text(g.id) ?? '',
      tier,
      verdict,
      thresholdLabel,
      counterexampleRef: text(g.counterexample_ref),
      sealedHoldout: Boolean(nonBlank(g.sealed_holdout_ref)),
      externalPackId: text(g.external_pack_id),
      addedBy,
      hasCheckArgv: Array.isArray(g.check_argv) && g.check_argv.length > 0,
      ...(verifiedCandidateRef ? { verifiedCandidateRef } : {}),
      ...(verifiedBasisDigest ? { verifiedBasisDigest } : {}),
      ...(observedBasisDigest ? { observedBasisDigest } : {}),
      ...(verifiedAt ? { verifiedAt } : {}),
    };
  }).filter(g => Boolean(g.id));

  const metrics: MetricNodeView[] = list(tr.metrics, 'metrics').map(item => {
    const m = record(item);
    const ratchet = record(m.ratchet);
    const history: MetricPointView[] = list(m.history, 'history')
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
          failingGateIds: list(pt.failing_gate_ids).map(text).filter((id): id is string => id !== null),
          basisDigest: text(pt.basis_digest),
          relativeVariance,
        } as MetricPointView;
      })
      .filter((pt): pt is MetricPointView => pt !== null);

    return {
      id: text(m.id) ?? '',
      title: text(m.title) ?? text(m.metric) ?? text(m.id) ?? '',
      metric: text(m.metric) ?? text(m.id) ?? '',
      unit: text(m.unit) ?? '',
      higherIsBetter: m.higher_is_better === true,
      theoreticalBound:
        typeof m.theoretical_bound === 'number' && Number.isFinite(m.theoretical_bound)
          ? m.theoretical_bound
          : null,
      primary: m.primary !== false,
      runnerStrategy: (m.runner_strategy === 'paired_abba' ? 'paired_abba' : 'single_shot') as MetricNodeView['runnerStrategy'],
      sealedHoldout: Boolean(nonBlank(m.sealed_holdout_ref)),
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
      supersededRevisionCount: Array.isArray(m.superseded_revisions) ? m.superseded_revisions.length : 0,
      hasMeasureArgv: Array.isArray(m.measure_argv) && m.measure_argv.length > 0,
    };
  }).filter(m => Boolean(m.id));

  let pendingOwnerGate: OwnerGateView | null = null;
  if (tr.pending_owner_gate && typeof tr.pending_owner_gate === 'object') {
    const pog = record(tr.pending_owner_gate);
    const gateId = text(pog.gate_id);
    if (gateId) {
      pendingOwnerGate = {
        gateId,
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
    revision: count(tr.revision, 1),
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

function parseMountedSuites(raw: unknown, { text, list }: TreeReader): MountedSuiteView[] {
  return list(raw, 'suites')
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

export function parseMountedVerifyTree(raw: unknown, reader: TreeReader = fullTree): MountedVerifyTreeView | null {
  const { text, list } = reader;
  const m = record(raw);
  if (m.schema_version !== 'mounted_verify_tree_explorer_v0') return null;
  let publicPack: MountedPackView | null = null;
  if (m.public_pack && typeof m.public_pack === 'object') {
    const pp = record(m.public_pack);
    const suites = parseMountedSuites(pp.suites, reader);
    const packId = text(pp.pack_id);
    if (packId) {
      publicPack = {
        packId,
        repository: null,
        tiers: [text(pp.tier) ?? 'L0_L1_public'],
        accessMode: 'public',
        mountStatus: 'mounted_verified',
        gitHead: null,
        manifestSha256: null,
        description: null,
        suiteCount: count(pp.suite_count, suites.length),
        verifiedSuiteCount: count(pp.verified_suite_count, suites.filter(suite => suite.sha256Verified).length),
        boundGateId: null,
        boundGateVerdict: null,
        suites,
      };
    }
  }
  const externalPacks: MountedPackView[] = list(m.external_packs, 'packs')
    .map(item => {
      const ep = record(item);
      const packId = text(ep.pack_id);
      if (!packId) return null;
      const suites = parseMountedSuites(ep.suites, reader);
      const bv = ep.bound_gate_verdict;
      const boundGateVerdict: MountedPackView['boundGateVerdict'] =
        bv === 'passed' || bv === 'failed' || bv === 'unverified' ? bv : null;
      return {
        packId,
        repository: text(ep.repository),
        tiers: list(ep.tiers).map(text).filter((t): t is string => t !== null),
        accessMode: text(ep.access_mode),
        mountStatus: text(ep.mount_status) ?? 'missing_checkout',
        gitHead: text(ep.git_head),
        manifestSha256: text(ep.manifest_sha256),
        description: text(ep.description),
        suiteCount: count(ep.suite_count, suites.length),
        verifiedSuiteCount: count(ep.verified_suite_count, suites.filter(suite => suite.sha256Verified).length),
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
    totalExternalPacks: count(m.total_external_packs, externalPacks.length),
    totalExternalSuites: count(m.total_external_suites, externalPacks.reduce((acc, p) => acc + p.suiteCount, 0)),
    unboundExternalPackIds: list(m.unbound_external_pack_ids, 'packs').map(text).filter((id): id is string => id !== null),
  };
}
