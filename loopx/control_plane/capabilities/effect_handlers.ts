import {
  lazyHandler,
  type EffectRuntimeHandlerEntry,
} from "../effect_runtime_handler_registry.ts";
import { requireNonEmptyString as requiredString } from "../runtime_decode.ts";

export function createCapabilitiesEffectHandlers(): readonly EffectRuntimeHandlerEntry[] {
  return [
    ["capabilities.periodic_report.progress.select", lazyHandler(() => import("./periodic_report_progress.ts"), ({selectPeriodicReportProgress}) => selectPeriodicReportProgress)],
    ["capabilities.periodic_report.approval_retry.select", lazyHandler(() => import("./periodic_report_progress.ts"), ({selectPeriodicReportApprovalRetry}) => selectPeriodicReportApprovalRetry)],
    ["decision_context.hook", lazyHandler(() => import("./decision_context_hook.ts"), ({decisionContextHook}) => decisionContextHook)],
    ["capabilities.issue_fix.monitor_reconciliation.plan", lazyHandler(() => import("./issue_fix_monitor_reconciliation.ts"), ({planIssueFixMonitorReconciliation}) => planIssueFixMonitorReconciliation)],
    ["capabilities.change_scope_budget.assess", lazyHandler(() => import("./change_scope_budget.ts"), ({assessChangeScopeBudget}) => assessChangeScopeBudget)],
    ["capabilities.change_quality.validation_gate", lazyHandler(() => import("./change_quality_validation.ts"), ({qualifyChangeQualityValidation}) => qualifyChangeQualityValidation)],
    ["capabilities.pr_review.approval_closeout.plan", lazyHandler(() => import("./pr_review_approval_closeout.ts"), ({planPrReviewApprovalCloseout}) => planPrReviewApprovalCloseout)],
    ["capabilities.pr_review.conclusion.select", lazyHandler(() => import("./pr_review_approval_closeout.ts"), ({selectPrReviewConclusion}) => selectPrReviewConclusion)],
    ["capabilities.pr_review.risk_lane.classify", lazyHandler(() => import("./pr_review_approval_closeout.ts"), ({classifyPrReviewRiskLane}) => classifyPrReviewRiskLane)],
    ["capabilities.pr_review.configuration", lazyHandler(() => import("./pr_review_order.ts"), ({prReviewConfiguration}) => prReviewConfiguration)],
    ["capabilities.pr_review.order", lazyHandler(() => import("./pr_review_order.ts"), ({orderPrReviewQueue}) => orderPrReviewQueue)],
    ["material_lifecycle.plan_wave_rerank", lazyHandler(() => import("./material_wave_ranking.ts"), ({planMaterialWaveRerank}) => planMaterialWaveRerank)],
    [
      "governed_capability.validate_result",
      lazyHandler(() => import("../governed_capability.ts"), ({validateGovernedCapabilityResult}) => (params) => validateGovernedCapabilityResult({
        value: params.value,
        invocation_id: requiredString(params.invocation_id, "invocation_id"),
        effect_id: requiredString(params.effect_id, "effect_id"),
        result_schema: requiredString(params.result_schema, "result_schema"),
        effect_class: requiredString(params.effect_class, "effect_class"),
        transition_contract: params.transition_contract,
      })),
    ],
    [
      "governed_capability.validate_settlement_callback",
      lazyHandler(() => import("../governed_capability.ts"), ({validateGovernedCapabilitySettlementCallback}) => (params) => validateGovernedCapabilitySettlementCallback({
        payload: params.payload,
        effect_id: requiredString(params.effect_id, "effect_id"),
        effect_receipt_digest: requiredString(
          params.effect_receipt_digest,
          "effect_receipt_digest",
        ),
        require_receipt_digest: params.require_receipt_digest === true,
      })),
    ],
    [
      "capability_hook.agent_context.describe",
      lazyHandler(() => import("../subagent_context.ts"), ({describeSubagentContext}) => () => describeSubagentContext()),
    ],
    [
      "capability_hook.agent_context.project",
      lazyHandler(() => import("../goal_agent_context.ts"), ({evaluateGoalAgentContext}) => (params) => evaluateGoalAgentContext(params)),
    ],
    [
      "capability.improvement.inspect",
      lazyHandler(() => import("./goal_capability_organization.ts"), ({inspectImprovementPolicy}) => (params) => inspectImprovementPolicy(params.policy)),
    ],
    [
      "capability.improvement.configuration",
      lazyHandler(() => import("./goal_capability_organization.ts"), ({planImprovementConfiguration}) => (params) => planImprovementConfiguration(params)),
    ],
    [
      "capability_hook.interaction_projection.validate_registration",
      lazyHandler(() => import("../capability_hooks.ts"), ({validateInteractionProjectionHookRegistration}) => (params) => validateInteractionProjectionHookRegistration(
        params.registration,
      )),
    ],
    [
      "capability_hook.interaction_projection.validate",
      lazyHandler(() => import("../capability_hooks.ts"), ({validateInteractionProjectionHookInvocation}) => (params) => validateInteractionProjectionHookInvocation({
        registration: params.registration,
        result: params.result,
      })),
    ],
    [
      "capability_hook.turn_start.validate_registration",
      lazyHandler(() => import("../capability_hooks.ts"), ({validateTurnStartHookRegistration}) => (params) => validateTurnStartHookRegistration(params.registration)),
    ],
    ["capability_hook.turn_context.validate_registration", lazyHandler(() => import("../turn_driver/capability_context.ts"),
      ({validateTurnContextRegistration}) => (params) => validateTurnContextRegistration(params.registration))],
    ["capability_hook.turn_context.validate", lazyHandler(() => import("../turn_driver/capability_context.ts"),
      ({validateTurnContextContribution}) => validateTurnContextContribution)],
    ["capability_hook.turn_context.project", lazyHandler(() => import("../turn_driver/capability_context.ts"),
      ({projectTurnContext}) => projectTurnContext)],
    [
      "capability_hook.turn_start.validate",
      lazyHandler(() => import("../capability_hooks.ts"), ({validateTurnStartHookInvocation}) => (params) => validateTurnStartHookInvocation({
        registration: params.registration,
        result: params.result,
      })),
    ],
    [
      "capability_hook.post_writeback.transaction",
      lazyHandler(() => import("../post_writeback_hook_transaction.ts"), ({evaluatePostWritebackHookTransaction}) => evaluatePostWritebackHookTransaction),
    ],
    ["external_evidence.discover", lazyHandler(() => import("./external_evidence.ts"), ({projectExternalEvidenceDiscovery}) => projectExternalEvidenceDiscovery)],
    ["external_evidence.plan", lazyHandler(() => import("./external_evidence.ts"), ({planExternalEvidenceRequest}) => planExternalEvidenceRequest)],
    ["external_evidence.receipt", lazyHandler(() => import("./external_evidence.ts"), ({recordExternalEvidenceReceiptObservation}) => recordExternalEvidenceReceiptObservation)],
    ["external_evidence.admit", lazyHandler(() => import("./external_evidence.ts"), ({evaluateExternalEvidenceAdmission}) => evaluateExternalEvidenceAdmission)],
    ["external_evidence.retire", lazyHandler(() => import("./external_evidence.ts"), ({projectExternalEvidenceRetirement}) => projectExternalEvidenceRetirement)],
    ["content_reference.search", lazyHandler(() => import("./content_reference.ts"), ({searchContentReferences}) => searchContentReferences)],
    ["content_reference.capture", lazyHandler(() => import("./content_reference.ts"), ({captureContentReference}) => captureContentReference)],
    ["content_reference.draft", lazyHandler(() => import("./content_reference.ts"), ({planReferenceDraft}) => planReferenceDraft)],
    ["content_media.plan", lazyHandler(() => import("./content_media.ts"), ({validateMediaPlan}) => validateMediaPlan)],
    ["content_media.transition", lazyHandler(() => import("./content_media.ts"), ({transitionMediaRender}) => transitionMediaRender)],
    ["content_media.result", lazyHandler(() => import("./content_media.ts"), ({validateMediaResult}) => validateMediaResult)],
    ["content_media.image_plan", lazyHandler(() => import("./content_media_image.ts"), ({validateImagePlan}) => validateImagePlan)],
    ["content_media.image_transition", lazyHandler(() => import("./content_media_image.ts"), ({transitionImage}) => transitionImage)],
    ["content_media.generation_plan", lazyHandler(() => import("./content_media_generation.ts"), ({validateGenerationPlan}) => validateGenerationPlan)],
    ["content_media.generation_transition", lazyHandler(() => import("./content_media_generation.ts"), ({transitionGeneration}) => transitionGeneration)],
    ["reward_memory.decision.plan", lazyHandler(() => import("./reward_memory_decision.ts"), ({planRewardMemoryDecision}) => planRewardMemoryDecision)],
    ["reward_memory.decision.project", lazyHandler(() => import("./reward_memory_decision.ts"), ({projectRewardMemoryDecision}) => projectRewardMemoryDecision)],
    ["reward_memory.read_authority.surface_checkpoints", lazyHandler(() => import("./reward_memory_decision.ts"), ({buildRewardMemorySurfaceReadCheckpoints}) => buildRewardMemorySurfaceReadCheckpoints)],
    ["reward_memory.binding.select", lazyHandler(() => import("./reward_memory_binding.ts"), ({selectRewardMemoryBinding}) => selectRewardMemoryBinding)],
    ["reward_memory.binding.plan", lazyHandler(() => import("./reward_memory_binding.ts"), ({planRewardMemoryBinding}) => planRewardMemoryBinding)],
    ["reward_memory.binding.patch", lazyHandler(() => import("./reward_memory_binding.ts"), ({patchRewardMemoryBinding}) => patchRewardMemoryBinding)],
    ["reward_memory.binding.verify_readback", lazyHandler(() => import("./reward_memory_binding.ts"), ({verifyRewardMemoryBindingReadback}) => verifyRewardMemoryBindingReadback)],
    ["reward_memory.binding.project", lazyHandler(() => import("./reward_memory_binding.ts"), ({projectRewardMemoryBindings}) => projectRewardMemoryBindings)],
    ["reward_memory.app_outcome.bind", lazyHandler(() => import("./reward_memory_app_outcome.ts"), ({bindRewardMemoryAppOutcome}) => bindRewardMemoryAppOutcome)],
    ["reward_memory.app_outcome.identity", lazyHandler(() => import("./reward_memory_app_outcome.ts"), ({rewardMemoryAppOutcomeIdentity}) => rewardMemoryAppOutcomeIdentity)],
    [
      "domain_pack.external_event_ledger.apply",
      lazyHandler(() => import("../domain_pack/external_event_ledger.ts"), ({applyExternalEventLedgerFromRuntime}) => applyExternalEventLedgerFromRuntime),
    ],
    [
      "domain_pack.external_event_ledger.project",
      lazyHandler(() => import("../domain_pack/external_event_ledger.ts"), ({projectExternalEventLedgerFromRuntime}) => projectExternalEventLedgerFromRuntime),
    ],
    [
      "domain_pack.external_event_ledger.verify",
      lazyHandler(() => import("../domain_pack/external_event_ledger.ts"), ({verifyExternalEventLedgerFromRuntime}) => verifyExternalEventLedgerFromRuntime),
    ],
  ];
}
