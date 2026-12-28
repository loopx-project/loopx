/**
 * Built-in LoopX DomainCapabilities converged under `loopx_domain_capability_contract_v0`.
 *
 * Induces and validates the unified TypeScript DomainCapability contract bottom-up
 * across six real built-in capabilities spanning four heterogeneous families:
 * 1. `issue_fix` — GitHub engineering workflow & grouped `continuous_monitor` reconciler
 * 2. `pr_review_queue` — Multi-repository exact-head PR review ordering & closeout gate
 * 3. `material_lifecycle` — VOI-stratified horizon-wave material queue reranking
 * 4. `explore_scientific` — Quantitative research & RSI capability mounting `AcceptanceTree`
 *    and the four non-neuroscientific operators (`scoped_yardstick_fidelity`,
 *    `counterfactual_continuation`, `checkpoint_ratchet` / `trajectory_plateau`,
 *    and `evolutionary_population`)
 * 5. `periodic_report` — Completed-stage progress & approval-retry selector
 * 6. `goal_capability_organization` — Bounded capability trial advisor + `AgentContextProvider`
 */

import {
  improvementContextProvider,
  planCapabilityImprovement,
} from "../capabilities/goal_capability_organization.ts";
import type { MonitorReconciliationStep } from "../capabilities/issue_fix_monitor_reconciliation.ts";
import type { JsonObject } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { requireBoolean, requireJsonObject, requireStringArray } from "../runtime_decode.ts";
import {
  BUILTIN_DOMAIN_CAPABILITY_RUNTIME_METHODS,
  createDomainCapabilityRegistry,
  createEffectHandlersFromDomainCapabilities,
  type DomainCapabilityDefinition,
  type DomainCapabilityRegistry,
  type KernelTransitionProposal,
} from "./capability_contract.ts";

export const BUILTIN_CORE_DOMAIN_PACK_ID = "loopx.builtin.core" as const;
export const BUILTIN_CORE_DOMAIN_PACK_VERSION = "2.4.3" as const;

export const ISSUE_FIX_DOMAIN_CAPABILITY: DomainCapabilityDefinition = {
  capability_id: "issue_fix",
  pack_id: BUILTIN_CORE_DOMAIN_PACK_ID,
  version: BUILTIN_CORE_DOMAIN_PACK_VERSION,
  title: "Issue-Fix PR Lifecycle and Grouped Monitor Reconciliation",
  kind: "operator",
  entrypoint: "loopx/control_plane/capabilities/issue_fix_monitor_reconciliation.ts",
  autonomy_ceiling: "delivery",
  side_effect: "read_only",
  requires_network: false,
  inject: {
    runtime_capabilities: ["external_evidence_poll"],
    scientific_operators: [],
    context_phases: [],
  },
  domain_state: {
    stream_ids: ["feasibility", "pr_lifecycle", "repository_snapshots"],
    stable_key_fields: ["repository", "issue_ref", "pr_ref"],
    idempotency_fingerprint_field: "observation_fingerprint",
    additional_forbidden_fields: ["raw_issue_body", "raw_review_body", "raw_check_log"],
  },
  operations: [
    {
      opcode: "capabilities.issue_fix.monitor_reconciliation.plan",
      side_effect: "read_only",
      summary: "Reconcile grouped GitHub PR lifecycle buckets into idempotent continuous_monitor steps",
      handler: async (params) => {
        const { planIssueFixMonitorReconciliation } = await import(
          "../capabilities/issue_fix_monitor_reconciliation.ts"
        );
        return planIssueFixMonitorReconciliation(params);
      },
    },
  ],
  propose_transitions: async (
    observation: JsonObject,
  ): Promise<readonly KernelTransitionProposal[]> => {
    const plan =
      observation.schema_version === "loopx_issue_fix_monitor_plan_result_v0"
        ? observation
        : (
            await import("../capabilities/issue_fix_monitor_reconciliation.ts")
          ).planIssueFixMonitorReconciliation(observation);
    const cadence = typeof observation.cadence === "string" ? observation.cadence : null;
    const rawSteps = Array.isArray(plan.steps)
      ? (plan.steps as unknown as MonitorReconciliationStep[])
      : [];
    if (rawSteps.length === 0) {
      return [
        {
          proposal_kind: "no_followup",
          reason_code: "no_active_issue_fix_monitor_buckets",
          evidence_summary: "Zero active issue-fix PR lifecycle monitor buckets.",
        },
      ];
    }
    return rawSteps.map((step): KernelTransitionProposal => {
      if (step.operation === "add") {
        const meta = step.metadata;
        return {
          proposal_kind: "continuous_monitor",
          target_key: step.target_key,
          action_kind: step.action_kind,
          monitor_operation: "add",
          cadence: typeof meta.cadence === "string" ? meta.cadence : cadence,
          result_hash: typeof meta.result_hash === "string" ? meta.result_hash : null,
          material_change: true,
          summary: step.text,
        };
      }
      if (step.operation === "observe" || step.operation === "reactivate") {
        const obs = step.observation;
        return {
          proposal_kind: "continuous_monitor",
          target_key: step.target_key,
          action_kind: "issue_fix_pr_state_watch",
          monitor_operation: step.operation,
          cadence: typeof obs.cadence === "string" ? obs.cadence : cadence,
          result_hash: typeof obs.result_hash === "string" ? obs.result_hash : null,
          material_change: Boolean(obs.material_change),
          summary: step.reason,
        };
      }
      if (step.operation === "complete") {
        return {
          proposal_kind: "continuous_monitor",
          target_key: step.target_key,
          action_kind: "issue_fix_pr_state_watch",
          monitor_operation: "complete",
          cadence,
          result_hash: null,
          material_change: true,
          summary: step.evidence,
        };
      }
      return {
        proposal_kind: "continuous_monitor",
        target_key: step.target_key,
        action_kind: "issue_fix_pr_state_watch",
        monitor_operation: "unchanged",
        cadence,
        result_hash: null,
        material_change: false,
        summary: `Issue-fix monitor bucket ${step.target_key} is unchanged.`,
      };
    });
  },
  project_frontstage: async (observation: JsonObject) => {
    const plan =
      observation.schema_version === "loopx_issue_fix_monitor_plan_result_v0"
        ? observation
        : (
            await import("../capabilities/issue_fix_monitor_reconciliation.ts")
          ).planIssueFixMonitorReconciliation(observation);
    const activeBuckets = Number(plan.active_bucket_count ?? 0);
    const activeMembers = Number(plan.active_member_count ?? 0);
    const nextDueAt = typeof plan.next_due_at === "string" ? plan.next_due_at : null;
    return {
      status_label: activeBuckets > 0 ? "monitoring" : "quiet",
      headline:
        activeBuckets > 0
          ? `Watching ${String(activeMembers)} PR(s) across ${String(activeBuckets)} grouped lifecycle bucket(s)`
          : "No active issue-fix PR lifecycle buckets require monitoring",
      metrics: {
        active_bucket_count: activeBuckets,
        active_member_count: activeMembers,
        next_due_at: nextDueAt,
      },
      highlights: nextDueAt
        ? [`Next grouped monitor check due at ${nextDueAt}`]
        : ["All watched PR buckets are empty or terminal"],
    };
  },
};

export const PR_REVIEW_QUEUE_DOMAIN_CAPABILITY: DomainCapabilityDefinition = {
  capability_id: "pr_review_queue",
  pack_id: BUILTIN_CORE_DOMAIN_PACK_ID,
  version: BUILTIN_CORE_DOMAIN_PACK_VERSION,
  title: "Multi-Repository Exact-Head Pull Request Review Queue and Closeout",
  kind: "verifier",
  entrypoint: "loopx/control_plane/capabilities/pr_review_approval_closeout.ts",
  autonomy_ceiling: "advisory",
  side_effect: "read_only",
  requires_network: false,
  inject: {
    runtime_capabilities: [],
    scientific_operators: [],
    context_phases: [],
  },
  domain_state: {
    stream_ids: ["review_configuration", "exact_head_opinions"],
    stable_key_fields: ["repository", "exact_head"],
    idempotency_fingerprint_field: "exact_head",
    additional_forbidden_fields: ["github_pat", "raw_diff"],
  },
  acceptance_tree_binding: {
    gate_prerequisite_policy: "boolean_gates_only",
    metric_ratchet_policy: "not_applicable",
    owner_gate_on_relaxation: true,
  },
  operations: [
    {
      opcode: "capabilities.pr_review.configuration",
      side_effect: "read_only",
      summary: "Normalize, patch, and resolve machine/goal/agent PR review order & CI wait policy",
      handler: async (params) => {
        const { prReviewConfiguration } = await import("../capabilities/pr_review_order.ts");
        return prReviewConfiguration(params);
      },
    },
    {
      opcode: "capabilities.pr_review.order",
      side_effect: "read_only",
      summary: "Order actionable PR review queue items across repository priority tiers",
      handler: async (params) => {
        const { orderPrReviewQueue } = await import("../capabilities/pr_review_order.ts");
        return orderPrReviewQueue(params);
      },
    },
    {
      opcode: "capabilities.pr_review.conclusion.select",
      side_effect: "read_only",
      summary: "Select effective exact-head review opinion and cross-model coverage status",
      handler: async (params) => {
        const { selectPrReviewConclusion } = await import(
          "../capabilities/pr_review_approval_closeout.ts"
        );
        return selectPrReviewConclusion(params);
      },
    },
    {
      opcode: "capabilities.pr_review.approval_closeout.plan",
      side_effect: "read_only",
      summary: "Evaluate exact-head approval closeout holds and blocking review objections",
      handler: async (params) => {
        const { planPrReviewApprovalCloseout } = await import(
          "../capabilities/pr_review_approval_closeout.ts"
        );
        return planPrReviewApprovalCloseout(params);
      },
    },
    {
      opcode: "capabilities.pr_review.risk_lane.classify",
      side_effect: "read_only",
      summary: "Classify PR review risk lane and anti-entropy review routing",
      handler: async (params) => {
        const { classifyPrReviewRiskLane } = await import(
          "../capabilities/pr_review_approval_closeout.ts"
        );
        return classifyPrReviewRiskLane(params);
      },
    },
  ],
  propose_transitions: async (
    observation: JsonObject,
  ): Promise<readonly KernelTransitionProposal[]> => {
    const closeout =
      observation.schema_version === "pull_request_review_approval_closeout_v0"
        ? observation
        : (
            await import("../capabilities/pr_review_approval_closeout.ts")
          ).planPrReviewApprovalCloseout(observation);
    const exactHead = String(closeout.exact_head ?? "unknown");
    const repo = String(closeout.repository ?? "repository");
    const status = String(closeout.status ?? "hold");
    if (status === "clear") {
      return [
        {
          proposal_kind: "no_followup",
          reason_code: "exact_head_review_clear",
          evidence_summary: `${repo} ${exactHead} has exact-head approval coverage with zero blocking reviews (merge authority remains maintainer-gated).`,
        },
      ];
    }
    if (status === "verification_required") {
      return [
        {
          proposal_kind: "advancement_task",
          target_key: `pr-review:${repo.replace("/", ":")}:${exactHead}`,
          action_kind: "pr_review_address_blockers",
          summary: `Verify or address blocking review objections on ${repo} (${exactHead}).`,
          required_write_scopes: [],
          required_capabilities: ["network"],
        },
      ];
    }
    const holds = Array.isArray(closeout.hold_reasons)
      ? closeout.hold_reasons.map(String).join(",")
      : "hold";
    return [
      {
        proposal_kind: "user_gate",
        decision_scope: `pr_review_hold:${exactHead}`,
        blocking_reason: `${repo} (${exactHead}) held on: ${holds}`,
        verification_check: "Publish exact-head review or reconcile head/state mismatch before closeout.",
      },
    ];
  },
  project_frontstage: async (observation: JsonObject) => {
    const closeout =
      observation.schema_version === "pull_request_review_approval_closeout_v0"
        ? observation
        : (
            await import("../capabilities/pr_review_approval_closeout.ts")
          ).planPrReviewApprovalCloseout(observation);
    const status = String(closeout.status ?? "hold");
    const holds = Array.isArray(closeout.hold_reasons) ? closeout.hold_reasons.length : 0;
    const blockers = Array.isArray(closeout.blocking_reviews)
      ? closeout.blocking_reviews.length
      : 0;
    return {
      status_label: status,
      headline: `PR ${String(closeout.exact_head ?? "")} closeout status: ${status}`,
      metrics: {
        hold_count: holds,
        blocking_review_count: blockers,
        observed_review_decision:
          typeof closeout.observed_review_decision === "string"
            ? closeout.observed_review_decision
            : null,
      },
      highlights: [
        `Holds: ${String(holds)}, blocking reviews: ${String(blockers)} (merge_authorized=false)`,
      ],
    };
  },
};

async function materialRerankSummary(
  observation: JsonObject,
): Promise<{ noChange: boolean; total: number; moved: number }> {
  const { MATERIAL_WAVE_RERANK_PLAN_SCHEMA_VERSION, planMaterialWaveRerank } =
    await import("../capabilities/material_wave_ranking.ts");
  const plan = observation.schema_version === MATERIAL_WAVE_RERANK_PLAN_SCHEMA_VERSION
    ? observation
    : planMaterialWaveRerank(observation);
  const refs = requireStringArray(plan.reordered_material_refs, "material plan reordered_material_refs");
  const noChange = requireBoolean(plan.no_change, "material plan no_change");
  const moves = plan.moves;
  if (!Array.isArray(moves) || moves.length > refs.length || noChange !== (moves.length === 0)) {
    throw new EffectRuntimeRequestError("material plan moves must agree with no_change and queue size");
  }
  return { noChange, total: refs.length, moved: moves.length };
}

export const MATERIAL_LIFECYCLE_DOMAIN_CAPABILITY: DomainCapabilityDefinition = {
  capability_id: "material_lifecycle",
  pack_id: BUILTIN_CORE_DOMAIN_PACK_ID,
  version: BUILTIN_CORE_DOMAIN_PACK_VERSION,
  title: "VOI-Stratified Horizon-Wave Material Lifecycle Ranking",
  kind: "operator",
  entrypoint: "loopx/control_plane/capabilities/material_wave_ranking.ts",
  autonomy_ceiling: "advisory",
  side_effect: "read_only",
  requires_network: false,
  inject: {
    runtime_capabilities: [],
    scientific_operators: [],
    context_phases: [],
  },
  domain_state: {
    stream_ids: ["material_queue", "wave_annotations"],
    stable_key_fields: ["material_ref"],
    idempotency_fingerprint_field: "plan_digest",
    additional_forbidden_fields: ["content", "raw_chat", "tool_output"],
  },
  operations: [
    {
      opcode: "material_lifecycle.plan_wave_rerank",
      side_effect: "read_only",
      summary: "Compute deterministic horizon-wave and cost-adjusted VOI material rerank preview",
      handler: async (params) => {
        const { planMaterialWaveRerank } = await import(
          "../capabilities/material_wave_ranking.ts"
        );
        return planMaterialWaveRerank(params);
      },
    },
  ],
  propose_transitions: async (
    observation: JsonObject,
  ): Promise<readonly KernelTransitionProposal[]> => {
    const { noChange, moved } = await materialRerankSummary(observation);
    if (noChange) {
      return [
        {
          proposal_kind: "no_followup",
          reason_code: "material_wave_order_already_optimal",
          evidence_summary: "Material queue order already satisfies horizon-wave and VOI constraints.",
        },
      ];
    }
    return [
      {
        proposal_kind: "user_gate",
        decision_scope: "material_lifecycle:apply_wave_rerank",
        blocking_reason: `Reordering ${String(moved)} materials requires owner confirmation.`,
        verification_check: "Review top-window load-bearing coverage and approve apply_wave_rerank.",
      },
    ];
  },
  project_frontstage: async (observation: JsonObject) => {
    const { noChange, total, moved } = await materialRerankSummary(observation);
    return {
      status_label: noChange ? "aligned" : "rerank_proposed",
      headline: `Proposed rank changes for ${String(moved)} of ${String(total)} materials`,
      metrics: {
        total_items: total,
        moved_count: moved,
      },
      highlights: [
        !noChange
          ? "Preview ready for owner-gated apply (apply_authorized=false)"
          : "Queue order unchanged",
      ],
    };
  },
};

export const EXPLORE_SCIENTIFIC_DOMAIN_CAPABILITY: DomainCapabilityDefinition = {
  capability_id: "explore_scientific",
  pack_id: BUILTIN_CORE_DOMAIN_PACK_ID,
  version: BUILTIN_CORE_DOMAIN_PACK_VERSION,
  title: "Quantitative Explore & Four Non-Neuroscientific Methodology Operators",
  kind: "operator",
  entrypoint: "loopx/control_plane/capabilities/checkpoint_ratchet.ts",
  autonomy_ceiling: "advisory",
  side_effect: "read_only",
  requires_network: false,
  inject: {
    runtime_capabilities: [],
    scientific_operators: [
      "scoped_yardstick_fidelity",
      "counterfactual_continuation",
      "checkpoint_ratchet",
      "evolutionary_population",
      "trajectory_plateau",
      "budgeted_continuation",
    ],
    context_phases: [],
  },
  domain_state: {
    stream_ids: ["explore_findings", "checkpoint_lineage", "dead_end_ledger"],
    stable_key_fields: ["node_id", "checkpoint_id", "candidate_ref"],
    idempotency_fingerprint_field: "source_state_sha256",
    additional_forbidden_fields: ["raw_trajectory", "verifier_stdout"],
  },
  scientific_operators: [
    {
      operator_id: "scoped_yardstick_fidelity",
      opcode: "explore.yardstick_fidelity.evaluate",
      output_schema_version: "scoped_yardstick_fidelity_v0",
      summary: "Multi-point Kendall tau-b / Spearman rho proxy-vs-authoritative concordance & frontier bias-cliff detector",
    },
    {
      operator_id: "counterfactual_continuation",
      opcode: "explore.counterfactual_continuation.evaluate",
      output_schema_version: "counterfactual_continuation_eval_v0",
      summary: "Same-checkpoint isolated counterfactual branching tau_B(s; a, a_0, pi) with 5-D marginal cost accounting",
    },
    {
      operator_id: "checkpoint_ratchet",
      opcode: "explore.checkpoint_ratchet.evaluate",
      output_schema_version: "checkpoint_ratchet_decision_v0",
      summary: "Self-calibrating H2 incumbent Git-tree ratchet, dead-end exclusion ledger, and counterfactual fork brief",
    },
    {
      operator_id: "evolutionary_population",
      opcode: "explore.evolutionary_population.evaluate",
      output_schema_version: "evolutionary_population_plan_v0",
      summary: "Mechanism-island elite selection, orthogonal crossover pairs, and Goodhart proxy quarantine",
    },
    {
      operator_id: "trajectory_plateau",
      opcode: "explore.trajectory_plateau.evaluate",
      output_schema_version: "trajectory_plateau_eval_v0",
      summary: "Unit-scale-invariant noise-floor & tail-stagnation meta-action detector",
    },
    {
      operator_id: "budgeted_continuation",
      opcode: "explore.budgeted_continuation.evaluate",
      output_schema_version: "budgeted_continuation_plan_v0",
      summary: "Confirmation-deadline back-scheduler across remaining wall/token/slot budgets",
    },
  ],
  acceptance_tree_binding: {
    gate_prerequisite_policy: "m1_behavior_before_efficiency",
    metric_ratchet_policy: "incumbent_monotonic_ratchet",
    owner_gate_on_relaxation: true,
  },
  operations: [
    {
      opcode: "explore.yardstick_fidelity.evaluate",
      side_effect: "read_only",
      summary: "Evaluate scoped multi-point Yardstick fidelity and frontier bias cliffs",
      handler: async (params) => {
        const { evaluateScopedYardstickFidelity } = await import(
          "../capabilities/yardstick_fidelity.ts"
        );
        return evaluateScopedYardstickFidelity(params);
      },
    },
    {
      opcode: "explore.budgeted_continuation.evaluate",
      side_effect: "read_only",
      summary: "Back-schedule authoritative confirmation from remaining episode budgets",
      handler: async (params) => {
        const { evaluateBudgetedContinuationPlan } = await import(
          "../capabilities/budgeted_continuation.ts"
        );
        return evaluateBudgetedContinuationPlan(params);
      },
    },
    {
      opcode: "explore.counterfactual_continuation.evaluate",
      side_effect: "read_only",
      summary: "Evaluate same-checkpoint isolated counterfactual continuation pairs",
      handler: async (params) => {
        const { evaluateCounterfactualContinuations } = await import(
          "../capabilities/counterfactual_continuation.ts"
        );
        return evaluateCounterfactualContinuations(params);
      },
    },
    {
      opcode: "explore.evolutionary_population.evaluate",
      side_effect: "read_only",
      summary: "Plan mechanism-diverse elites, crossovers, mutations, and proxy quarantine",
      handler: async (params) => {
        const { evaluateEvolutionaryPopulation } = await import(
          "../capabilities/evolutionary_search.ts"
        );
        return evaluateEvolutionaryPopulation(params);
      },
    },
    {
      opcode: "explore.trajectory_plateau.evaluate",
      side_effect: "read_only",
      summary: "Evaluate self-calibrating trajectory plateau status and meta-action",
      handler: async (params) => {
        const { evaluateTrajectoryPlateau } = await import(
          "../capabilities/trajectory_plateau.ts"
        );
        return evaluateTrajectoryPlateau(params);
      },
    },
    {
      opcode: "explore.checkpoint_ratchet.evaluate",
      side_effect: "read_only",
      summary: "Evaluate H2 incumbent checkpoint ratchet, dead-end ledger, and counterfactual fork decision",
      handler: async (params) => {
        const { evaluateCheckpointRatchetDecision } = await import(
          "../capabilities/checkpoint_ratchet.ts"
        );
        return evaluateCheckpointRatchetDecision(params);
      },
    },
    {
      opcode: "methodology.operators.catalog",
      side_effect: "read_only",
      summary: "List canonical 5-stage methodology operators",
      handler: async (params) => {
        const { listStageMethodologyOperators } = await import(
          "../capabilities/stage_methodology_operator.ts"
        );
        return listStageMethodologyOperators(params);
      },
    },
    {
      opcode: "methodology.operator.verify_output",
      side_effect: "read_only",
      summary: "Verify methodology operator non-escalation invariants",
      handler: async (params) => {
        const { verifyMethodologyOperatorOutputHandler } = await import(
          "../capabilities/stage_methodology_operator.ts"
        );
        return verifyMethodologyOperatorOutputHandler(params);
      },
    },
  ],
  propose_transitions: async (
    observation: JsonObject,
  ): Promise<readonly KernelTransitionProposal[]> => {
    const decision =
      observation.schema_version === "checkpoint_ratchet_decision_v0"
        ? observation
        : ((
            await import("../capabilities/checkpoint_ratchet.ts")
          ).evaluateCheckpointRatchetDecision(observation) as unknown as JsonObject);
    const nodeId = String(decision.node_id ?? "root");
    const disposition = String(decision.ratchet_disposition ?? "continue_probing");
    const trigger = String(decision.ratchet_trigger ?? "none");

    if (
      disposition === "restore_incumbent_and_fork_session" ||
      disposition === "capture_incumbent_and_fork_session"
    ) {
      return [
        {
          proposal_kind: "advancement_task",
          target_key: `explore-ratchet:${nodeId}:fork`,
          action_kind: "explore_counterfactual_fork",
          summary: `Ratchet trigger '${trigger}' (${disposition}) on node ${nodeId}: pivot mechanism from confirmed incumbent checkpoint.`,
          required_write_scopes: [],
          required_capabilities: [],
        },
      ];
    }
    if (disposition === "restore_incumbent_only") {
      return [
        {
          proposal_kind: "advancement_task",
          target_key: `explore-ratchet:${nodeId}:restore`,
          action_kind: "explore_restore_incumbent",
          summary: `Restore confirmed incumbent checkpoint on node ${nodeId} after '${trigger}'.`,
          required_write_scopes: [],
          required_capabilities: [],
        },
      ];
    }
    if (disposition === "verify_micro_gain") {
      return [
        {
          proposal_kind: "advancement_task",
          target_key: `explore-ratchet:${nodeId}:verify`,
          action_kind: "explore_paired_confirmation",
          summary: `Run paired confirmation on noise-limited micro-gain for node ${nodeId}.`,
          required_write_scopes: [],
          required_capabilities: [],
        },
      ];
    }
    return [
      {
        proposal_kind: "no_followup",
        reason_code: `ratchet_${disposition}`,
        evidence_summary: `Node ${nodeId} ratchet disposition '${disposition}' (trigger: ${trigger}) requires no emergency branch restore.`,
      },
    ];
  },
  project_frontstage: async (observation: JsonObject) => {
    const decision =
      observation.schema_version === "checkpoint_ratchet_decision_v0"
        ? observation
        : ((
            await import("../capabilities/checkpoint_ratchet.ts")
          ).evaluateCheckpointRatchetDecision(observation) as unknown as JsonObject);
    const incumbent = requireJsonObject(
      decision.incumbent_checkpoint ?? {},
      "incumbent_checkpoint",
    );
    const deadEnds = requireJsonObject(
      decision.dead_end_ledger ?? { entries: [] },
      "dead_end_ledger",
    );
    const deadEndCount = Array.isArray(deadEnds.entries) ? deadEnds.entries.length : 0;
    const disposition = String(decision.ratchet_disposition ?? "continue_probing");
    const plateau = String(decision.plateau_status ?? "improving");
    return {
      status_label: disposition,
      headline: `Node ${String(decision.node_id ?? "")}: ${disposition} (plateau: ${plateau})`,
      metrics: {
        incumbent_value:
          typeof incumbent.authoritative_value === "number"
            ? incumbent.authoritative_value
            : null,
        should_fork_session: Boolean(decision.should_fork_session),
        dead_end_count: deadEndCount,
      },
      highlights: [
        `Trigger: ${String(decision.ratchet_trigger ?? "none")}, recommended meta-action: ${String(decision.recommended_meta_action ?? "continue")}`,
      ],
    };
  },
};

export const PERIODIC_REPORT_DOMAIN_CAPABILITY: DomainCapabilityDefinition = {
  capability_id: "periodic_report",
  pack_id: BUILTIN_CORE_DOMAIN_PACK_ID,
  version: BUILTIN_CORE_DOMAIN_PACK_VERSION,
  title: "Periodic Report Stage Progress and Approval-Retry Selection",
  kind: "operator",
  entrypoint: "loopx/control_plane/capabilities/periodic_report_progress.ts",
  autonomy_ceiling: "advisory",
  side_effect: "read_only",
  requires_network: false,
  inject: {
    runtime_capabilities: [],
    scientific_operators: [],
    context_phases: [],
  },
  domain_state: {
    stream_ids: ["periodic_report_windows"],
    stable_key_fields: ["agent_id", "completed_at"],
    idempotency_fingerprint_field: "revision",
  },
  operations: [
    {
      opcode: "capabilities.periodic_report.progress.select",
      side_effect: "read_only",
      summary: "Select completed non-meta outcomes and next actionable Todo for a report window",
      handler: async (params) => {
        const { selectPeriodicReportProgress } = await import(
          "../capabilities/periodic_report_progress.ts"
        );
        return selectPeriodicReportProgress(params);
      },
    },
    {
      opcode: "capabilities.periodic_report.approval_retry.select",
      side_effect: "read_only",
      summary: "Derive deterministic retry revision after rejected/cancelled report approval",
      handler: async (params) => {
        const { selectPeriodicReportApprovalRetry } = await import(
          "../capabilities/periodic_report_progress.ts"
        );
        return selectPeriodicReportApprovalRetry(params);
      },
    },
  ],
  propose_transitions: async (
    observation: JsonObject,
  ): Promise<readonly KernelTransitionProposal[]> => {
    const selected =
      observation.schema_version === "periodic_report_progress_selection_result_v0"
        ? observation
        : (
            await import("../capabilities/periodic_report_progress.ts")
          ).selectPeriodicReportProgress(observation);
    const outcomes = Array.isArray(selected.outcomes) ? selected.outcomes.length : 0;
    return [
      {
        proposal_kind: "no_followup",
        reason_code: "periodic_report_window_selected",
        evidence_summary: `Selected ${String(outcomes)} completed outcome(s) for periodic report projection.`,
      },
    ];
  },
  project_frontstage: async (observation: JsonObject) => {
    const selected =
      observation.schema_version === "periodic_report_progress_selection_result_v0"
        ? observation
        : (
            await import("../capabilities/periodic_report_progress.ts")
          ).selectPeriodicReportProgress(observation);
    const count = Array.isArray(selected.outcomes) ? selected.outcomes.length : 0;
    return {
      status_label: count > 0 ? "ready" : "empty_window",
      headline: `Periodic report window contains ${String(count)} completed outcome(s)`,
      metrics: {
        outcome_count: count,
        next_index: typeof selected.next_index === "number" ? selected.next_index : null,
      },
      highlights: [`Next actionable index: ${String(selected.next_index ?? "none")}`],
    };
  },
};

export const GOAL_CAPABILITY_ORGANIZATION_DOMAIN_CAPABILITY: DomainCapabilityDefinition = {
  capability_id: "goal_capability_organization",
  pack_id: BUILTIN_CORE_DOMAIN_PACK_ID,
  version: BUILTIN_CORE_DOMAIN_PACK_VERSION,
  title: "Goal-Scoped Reversible Capability Discovery and Trial Advisor",
  kind: "adapter",
  entrypoint: "loopx/control_plane/capabilities/goal_capability_organization.ts",
  autonomy_ceiling: "suggest_only",
  side_effect: "read_only",
  requires_network: false,
  inject: {
    runtime_capabilities: [],
    scientific_operators: [],
    context_phases: ["before_plan"],
  },
  domain_state: {
    stream_ids: ["capability_trial_ledger"],
    stable_key_fields: ["gap_ref", "capability_id"],
    idempotency_fingerprint_field: "trial_basis_digest",
  },
  context_providers: [improvementContextProvider],
  operations: [
    {
      opcode: "capabilities.goal_capability_organization.plan",
      side_effect: "read_only",
      summary: "Plan bounded, reversible capability discovery or trial recommendation without auto-enablement",
      handler: (params) =>
        planCapabilityImprovement(params.policy, params.observation, params.scope),
    },
  ],
  propose_transitions: (observation: JsonObject): readonly KernelTransitionProposal[] => {
    const plan =
      observation.schema_version === "goal_capability_improvement_plan_v0"
        ? observation
        : planCapabilityImprovement(
            observation.policy,
            observation.observation,
            observation.scope,
          );
    const rec = String(plan.recommendation ?? "continue_current_work");
    if (rec === "propose_reversible_trial" || rec === "inspect_trial_outcome") {
      const capId = String(plan.capability_id ?? "candidate");
      return [
        {
          proposal_kind: "user_gate",
          decision_scope: `capability_trial:${capId}`,
          blocking_reason: `Capability recommendation '${rec}' for '${capId}' (${String(plan.reason_code ?? "")}) requires explicit owner review.`,
          verification_check: "Verify effect_ref, rollback_ref, and trial_basis_digest before enabling.",
        },
      ];
    }
    return [
      {
        proposal_kind: "no_followup",
        reason_code: String(plan.reason_code ?? "improvement_off"),
        evidence_summary: `Capability organization advisor recommendation: ${rec}.`,
      },
    ];
  },
  project_frontstage: (observation: JsonObject) => {
    const plan =
      observation.schema_version === "goal_capability_improvement_plan_v0"
        ? observation
        : planCapabilityImprovement(
            observation.policy,
            observation.observation,
            observation.scope,
          );
    const rec = String(plan.recommendation ?? "continue_current_work");
    return {
      status_label: rec,
      headline: `Capability organization recommendation: ${rec}`,
      metrics: {
        mode: typeof plan.mode === "string" ? plan.mode : "off",
        reason_code: typeof plan.reason_code === "string" ? plan.reason_code : null,
      },
      highlights: ["Advisory only: never auto-enables capabilities or grants authority"],
    };
  },
};

export const BUILTIN_DOMAIN_CAPABILITIES: readonly DomainCapabilityDefinition[] = [
  ISSUE_FIX_DOMAIN_CAPABILITY,
  PR_REVIEW_QUEUE_DOMAIN_CAPABILITY,
  MATERIAL_LIFECYCLE_DOMAIN_CAPABILITY,
  EXPLORE_SCIENTIFIC_DOMAIN_CAPABILITY,
  PERIODIC_REPORT_DOMAIN_CAPABILITY,
  GOAL_CAPABILITY_ORGANIZATION_DOMAIN_CAPABILITY,
];

export const BUILTIN_DOMAIN_CAPABILITY_REGISTRY: DomainCapabilityRegistry =
  createDomainCapabilityRegistry(BUILTIN_DOMAIN_CAPABILITIES);

export function createBuiltinDomainCapabilityEffectHandlers(): Array<
  [string, (params: JsonObject) => unknown | Promise<unknown>]
> {
  return createEffectHandlersFromDomainCapabilities(
    BUILTIN_DOMAIN_CAPABILITY_REGISTRY,
  );
}

const BUILTIN_DOMAIN_CAPABILITY_HANDLER_MAP: ReadonlyMap<
  string,
  (params: JsonObject) => unknown | Promise<unknown>
> = (() => {
  const entries = createBuiltinDomainCapabilityEffectHandlers();
  const actual = entries.map(([method]) => method);
  const expected = [...BUILTIN_DOMAIN_CAPABILITY_RUNTIME_METHODS];
  if (
    actual.length !== expected.length ||
    actual.some((method, index) => method !== expected[index])
  ) {
    throw new Error(
      `BUILTIN_DOMAIN_CAPABILITY_RUNTIME_METHODS drift: expected [${expected.join(", ")}], got [${actual.join(", ")}]`,
    );
  }
  return new Map(entries);
})();

export async function dispatchBuiltinDomainCapabilityMethod(
  method: string,
  params: JsonObject,
): Promise<unknown> {
  const handler = BUILTIN_DOMAIN_CAPABILITY_HANDLER_MAP.get(method);
  if (!handler) {
    throw new EffectRuntimeRequestError(
      "unsupported Effect runtime method",
      "unsupported_method",
    );
  }
  return await handler(params);
}
