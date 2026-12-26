import {
  lazyHandler,
  type EffectRuntimeHandlerEntry,
} from "../effect_runtime_handler_registry.ts";

export function createQuotaEffectHandlers(): readonly EffectRuntimeHandlerEntry[] {
  return [
    ["scheduler.state_transition.evaluate", lazyHandler(() => import("../scheduler/state_transition_rules.ts"), ({evaluateSchedulerStateTransition}) => evaluateSchedulerStateTransition)],
    ["scheduler.automation_liveness.evaluate", lazyHandler(() => import("../scheduler/automation_liveness_policy.ts"), ({evaluateAutomationLivenessPolicy}) => evaluateAutomationLivenessPolicy)],
    ["scheduler.hint.project", lazyHandler(() => import("../scheduler/hint.ts"), ({projectSchedulerHint}) => projectSchedulerHint)],
    ["quota.spend_ceiling.manage", lazyHandler(() => import("./spend_ceiling.ts"), ({manageSpendCeiling}) => manageSpendCeiling)],
    ["quota.automation_cadence.manage", lazyHandler(() => import("./automation_cadence.ts"), ({manageAutomationCadence}) => manageAutomationCadence)],
    ["quota.automation_cadence.admit", lazyHandler(() => import("./automation_cadence.ts"), ({admitAutomationStart}) => admitAutomationStart)],
    ["quota.automation_cadence.confirm_start", lazyHandler(() => import("./automation_cadence.ts"), ({confirmAutomationStart}) => confirmAutomationStart)],
    ["scheduler.state.evaluate", lazyHandler(() => import("../scheduler/state_store.ts"), ({evaluateSchedulerStateOperation}) => evaluateSchedulerStateOperation)],
    ["scheduler.state.load", lazyHandler(() => import("../scheduler/state_store.ts"), ({loadSchedulerState}) => loadSchedulerState)],
    ["scheduler.state.write", lazyHandler(() => import("../scheduler/state_store.ts"), ({writeSchedulerState}) => writeSchedulerState)],
    [
      "quota.delivery_workspace_causality.evaluate",
      lazyHandler(() => import("./settlement_workspace_causality.ts"), ({evaluateDeliveryWorkspaceCausality}) => evaluateDeliveryWorkspaceCausality),
    ],
    [
      "quota.slot_preview.evaluate",
      lazyHandler(() => import("./slot_preview_policy.ts"), ({evaluateSlotPreviewPolicy}) => evaluateSlotPreviewPolicy),
    ],
    [
      "quota.blocked_transition_notice.evaluate",
      lazyHandler(
        () => import("./blocked_transition_notice_policy.ts"),
        ({evaluateBlockedTransitionNoticePolicy}) => evaluateBlockedTransitionNoticePolicy,
      ),
    ],
    ["quota.spend.commit", lazyHandler(() => import("./spend_commit.ts"), ({evaluateQuotaSpendCommit}) => evaluateQuotaSpendCommit)],
    ["quota.void.commit", lazyHandler(() => import("./void_commit.ts"), ({evaluateQuotaVoidCommit}) => evaluateQuotaVoidCommit)],
    ["quota.settlement.read", lazyHandler(() => import("./settlement_readback.ts"), ({readQuotaSettlement}) => readQuotaSettlement)],
    ["quota.causal_wait_lease.retire", lazyHandler(() => import("./causal_wait_lease_retirement.ts"), ({retireSettledCausalWaitLease}) => retireSettledCausalWaitLease)],
    ["quota.execution_loss_closeout.commit", lazyHandler(() => import("./execution_loss_closeout.ts"), ({commitExecutionLossCloseout}) => commitExecutionLossCloseout)],
    ["quota.side_effect_free_turn_archival.commit", lazyHandler(() => import("./side_effect_free_turn_archival.ts"), ({commitSideEffectFreeTurnArchival}) => commitSideEffectFreeTurnArchival)],
    ["quota.heartbeat_receipt.select", lazyHandler(() => import("./heartbeat_receipt_identity.ts"), ({projectHeartbeatReceiptSelection}) => projectHeartbeatReceiptSelection)],
    ["quota.semantic_replan_guard.validate", lazyHandler(() => import("./semantic_replan_guard.ts"), ({validateSemanticReplanGuard}) => validateSemanticReplanGuard)],
    [
      "quota.prior_host_turn_closeout.preflight",
      lazyHandler(() => import("./unsettled_host_turn_recovery.ts"), ({preflightPriorHostTurnCloseout}) => preflightPriorHostTurnCloseout),
    ],
    [
      "quota.unsettled_host_turn_recovery.read",
      lazyHandler(() => import("./unsettled_host_turn_recovery.ts"), ({readUnsettledHostTurnRecovery}) => readUnsettledHostTurnRecovery),
    ],
    ["quota.turn_envelope.evaluate", lazyHandler(() => import("./turn_envelope.ts"), ({evaluateTurnEnvelope}) => evaluateTurnEnvelope)],
    ["quota.heartbeat_guidance.build", lazyHandler(() => import("./heartbeat_guidance_policy.ts"), ({buildHeartbeatRecommendationPolicy}) => buildHeartbeatRecommendationPolicy)],
    ["quota.heartbeat_guidance.action_selection_recovery", lazyHandler(() => import("./heartbeat_guidance_policy.ts"), ({buildActionSelectionRecoveryRecommendationPolicy}) => buildActionSelectionRecoveryRecommendationPolicy)],
    ["quota.cooldown", lazyHandler(() => import("./run_decision.ts"), ({quotaCooldownSeconds}) =>
      params => quotaCooldownSeconds(params, typeof params.quota_attempt === "number" ? params.quota_attempt : 1))],
    ["quota.run_decision", lazyHandler(() => import("./run_decision.ts"), ({admitQuotaRunDecision}) => admitQuotaRunDecision)],
    ["quota.workspace_guard_stall.evaluate", lazyHandler(() => import("./workspace_guard_stall.ts"), ({evaluateWorkspaceGuardStall}) => evaluateWorkspaceGuardStall)],
    ["quota.scoped_override.project", lazyHandler(() => import("./scoped_override.ts"), ({projectScopedOverride}) => projectScopedOverride)],
    ["quota.task_orchestration.admit", lazyHandler(() => import("./adaptive_children.ts"), ({admitAdaptiveChildren}) => admitAdaptiveChildren)],
    ["quota.write_scope_coverage", lazyHandler(() => import("../work_items/task_lease_acquire_decision.ts"), ({evaluateWriteScopeCoverage}) => evaluateWriteScopeCoverage)],
    ["quota.monitor_poll.commit", lazyHandler(() => import("./monitor_poll_commit.ts"), ({evaluateQuotaMonitorPollCommit}) => evaluateQuotaMonitorPollCommit)],
    ["quota.selected_todo.project", lazyHandler(() => import("./selected_todo_projection_policy.ts"), ({evaluateSelectedTodoProjectionPolicy}) => evaluateSelectedTodoProjectionPolicy)],
    ["quota.stall_repair.evaluate", lazyHandler(() => import("./stall_repair_policy.ts"), ({evaluateQuotaStallRepairPolicy}) => evaluateQuotaStallRepairPolicy)],
    ["scheduler.monitor_batch.replay", lazyHandler(() => import("../scheduler/monitor_batch.ts"), ({replayLegacyMonitorBatch}) => replayLegacyMonitorBatch)],
    ["scheduler.monitor_target.select", lazyHandler(() => import("../scheduler/monitor_successor.ts"), ({selectMonitorTodoRequest}) => selectMonitorTodoRequest)],
    [
      "quota.peer_orchestration.project",
      lazyHandler(() => import("./peer_orchestration.ts"), ({projectPeerOrchestration}) => (params) => projectPeerOrchestration(params)),
    ],
    [
      "heartbeat.task_body.evaluate",
      lazyHandler(() => import("../heartbeat/task_body_policy.ts"), ({evaluateHeartbeatTaskBody}) => evaluateHeartbeatTaskBody),
    ],
  ];
}
