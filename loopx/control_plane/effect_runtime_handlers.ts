import {
  effectIdsMatch,
  effectProgramFromOrderedSteps,
  interpretQuotaShouldRunPacket,
  interpretTurnResultPacket,
  settlementBindGate,
  settlementBindReduce,
  settlementReceipt,
  settlementIdentity,
  executionRequestSubject,
  settlementIdentityPayload,
  settlementPlanPayload,
  settlementResultPayload,
  SETTLEMENT_BINDING_KINDS,
  SETTLEMENT_FAILURE_KINDS,
  SETTLEMENT_STEP_KINDS,
  type JsonObject,
  type SettlementFailure,
  type SettlementFailureKind,
  type SettlementIdentityInput,
  type SettlementPlan,
  type SettlementReceipt,
  type SettlementResult,
  type SettlementStep,
  type SettlementStepKind,
} from "./effect_program.ts";

import { EffectRuntimeRequestError } from "./effect_runtime_errors.ts";
import type { SqliteRuntimeIdentity } from "./coordination/sqlite_runtime.ts";
import {
  optionalNonEmptyString as optionalString,
  requireBoolean,
  requireJsonObject as requiredObject,
  requireNonEmptyString as requiredString,
  requireStringLiteral,
  requireInteger,
} from "./runtime_decode.ts";


import type {TurnJournalInspectionRequest} from "./turn_driver/turn_journal.ts";

export type EffectRuntimeHandler = (params: JsonObject) => unknown | Promise<unknown>;

// Resolve only the selected module/handler, never cache its params or decision.
// Node owns module caching; the existing runtime fingerprint owns invalidation.
function lazyHandler<Module>(
  load: () => Promise<Module>,
  select: (module: Module) => EffectRuntimeHandler,
): EffectRuntimeHandler {
  let resolved: EffectRuntimeHandler | undefined;
  let loading: Promise<EffectRuntimeHandler> | undefined;
  return async (params) => {
    if (resolved !== undefined) return resolved(params);
    loading ??= load().then(select).then((fn) => {
      resolved = fn;
      loading = undefined;
      return fn;
    });
    return (await loading)(params);
  };
}

export interface EffectRuntimeHandlerContext {
  fingerprint: string;
  /** Physical publication path observed by the managed server, not its caller. */
  readonly infoPath?: string;
  readonly localRuntimeIdentity?: SqliteRuntimeIdentity;
  requestShutdown: () => void;
}

function asObject(value: unknown): JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as JsonObject)
    : {};
}

function settlementStepKind(value: unknown, label: string): SettlementStepKind {
  return requireStringLiteral(
    value,
    SETTLEMENT_STEP_KINDS,
    label,
    `${label} has an unsupported settlement step kind`,
  );
}

function settlementFailureKind(
  value: unknown,
  label: string,
): SettlementFailureKind {
  return requireStringLiteral(
    value,
    SETTLEMENT_FAILURE_KINDS,
    label,
    `${label} has an unsupported settlement failure kind`,
  );
}

function settlementIdentityInput(
  value: unknown,
  label = "identity",
): SettlementIdentityInput {
  const input = requiredObject(value, label);
  return {
    goal_id: requiredString(input.goal_id, `${label}.goal_id`),
    agent_id: requiredString(input.agent_id, `${label}.agent_id`),
    todo_id: optionalString(input.todo_id, `${label}.todo_id`),
    turn_instance_id: requiredString(
      input.turn_instance_id,
      `${label}.turn_instance_id`,
    ),
    replan_obligation_id: optionalString(
      input.replan_obligation_id,
      `${label}.replan_obligation_id`,
    ),
    ...(input.request_subject === undefined ? {} : {request_subject: executionRequestSubject(input.request_subject)}),
    ...(input.work_lane_obligation_id === undefined
      ? {}
      : {
          work_lane_obligation_id: optionalString(
            input.work_lane_obligation_id,
            `${label}.work_lane_obligation_id`,
          ),
        }),
  };
}

function settlementReceiptInput(
  value: unknown,
  label: string,
): SettlementReceipt {
  const receipt = requiredObject(value, label);
  return {
    step_kind: settlementStepKind(receipt.step_kind, `${label}.step_kind`),
    status: requiredString(receipt.status, `${label}.status`),
    effect_id: requiredString(receipt.effect_id, `${label}.effect_id`),
    ...(optionalString(receipt.source_ref, `${label}.source_ref`)
      ? { source_ref: optionalString(receipt.source_ref, `${label}.source_ref`)! }
      : {}),
  };
}

function settlementFailureInput(value: unknown, label: string): SettlementFailure {
  const failure = requiredObject(value, label);
  const details = failure.details === undefined
    ? undefined
    : requiredObject(failure.details, `${label}.details`);
  return {
    kind: settlementFailureKind(failure.kind, `${label}.kind`),
    step_kind: settlementStepKind(failure.step_kind, `${label}.step_kind`),
    reason: requiredString(failure.reason, `${label}.reason`),
    ...(details ? { details } : {}),
  };
}

function settlementResultInput(value: unknown, label: string): SettlementResult {
  const result = requiredObject(value, label);
  if (!Array.isArray(result.receipts)) {
    throw new EffectRuntimeRequestError(`${label}.receipts must be an array`);
  }
  const receipts = result.receipts.map((receipt, index) =>
    settlementReceiptInput(receipt, `${label}.receipts[${index}]`)
  );
  if (result.failure === null) {
    return { value: result.value, receipts, failure: null };
  }
  if (result.value !== null) {
    throw new EffectRuntimeRequestError(`${label} cannot carry both a value and a failure`);
  }
  return {
    value: null,
    receipts,
    failure: settlementFailureInput(result.failure, `${label}.failure`),
  };
}

function settlementStepInput(value: unknown, label: string): SettlementStep {
  const step = requiredObject(value, label);
  if (step.conditional !== undefined && step.conditional !== true) {
    throw new EffectRuntimeRequestError(`${label}.conditional must be true when present`);
  }
  return {
    kind: settlementStepKind(step.kind, `${label}.kind`),
    owner: requiredString(step.owner, `${label}.owner`),
    precondition: requiredString(step.precondition, `${label}.precondition`),
    idempotency_key_ref: requiredString(
      step.idempotency_key_ref,
      `${label}.idempotency_key_ref`,
    ),
    expected_receipt: requiredString(
      step.expected_receipt,
      `${label}.expected_receipt`,
    ),
    ...(optionalString(step.command_template, `${label}.command_template`)
      ? {
          command_template: optionalString(
            step.command_template,
            `${label}.command_template`,
          )!,
        }
      : {}),
    ...(step.conditional === true ? { conditional: true } : {}),
    ...(step.command_condition === undefined ? {} : {
      command_condition: requireStringLiteral(step.command_condition,
        ["todo_deliverable_complete"] as const, `${label}.command_condition`),
    }),
  };
}

function settlementPlanInput(value: unknown, label: string): SettlementPlan {
  const plan = requiredObject(value, label);
  if (!Array.isArray(plan.steps)) {
    throw new EffectRuntimeRequestError(`${label}.steps must be an array`);
  }
  return {
    identity: settlementIdentity(settlementIdentityInput(plan.identity, `${label}.identity`)),
    steps: plan.steps.map((step, index) =>
      settlementStepInput(step, `${label}.steps[${index}]`)
    ),
  };
}

function turnJournalInspectionRequest(
  value: unknown,
): TurnJournalInspectionRequest {
  const request = requiredObject(value, "turn_journal.inspect params");
  if (
    request.schema_version !==
      "loopx_turn_journal_interpretation_request_v0"
  ) {
    throw new EffectRuntimeRequestError("Turn-journal interpretation request schema mismatch");
  }
  let sessionRecoveryCheck: TurnJournalInspectionRequest["session_recovery_check"] = null;
  if (request.session_recovery_check !== null && request.session_recovery_check !== undefined) {
    const check = requiredObject(
      request.session_recovery_check,
      "turn_journal.inspect session_recovery_check",
    );
    const kind = requiredString(check.kind, "turn_journal.inspect session_recovery_check.kind");
    const outcome = requiredString(
      check.outcome,
      "turn_journal.inspect session_recovery_check.outcome",
    );
    if (kind !== "host_session_binding" || !["passed", "failed"].includes(outcome)) {
      throw new EffectRuntimeRequestError(
        "Turn-journal session recovery check is unsupported",
      );
    }
    sessionRecoveryCheck = {
      kind,
      outcome: outcome as "passed" | "failed",
      ...(typeof check.reason === "string" ? { reason: check.reason } : {}),
    };
  }
  return {
    schema_version: request.schema_version,
    journal: requiredObject(request.journal, "turn_journal.inspect journal"),
    goal_id: requiredString(request.goal_id, "turn_journal.inspect goal_id"),
    agent_id: requiredString(request.agent_id, "turn_journal.inspect agent_id"),
    turn_key: requiredString(request.turn_key, "turn_journal.inspect turn_key"),
    retry_failed: request.retry_failed === true,
    session_recovery_check: sessionRecoveryCheck,
    source_number_tokens: request.source_number_tokens,
  };
}

export function createEffectRuntimeHandlers(
  context: EffectRuntimeHandlerContext,
): ReadonlyMap<string, EffectRuntimeHandler> {
  return new Map<string, EffectRuntimeHandler>([
    [
      "runtime.ping",
      () => ({ ready: true, pid: process.pid, fingerprint: context.fingerprint,
        ...(context.infoPath === undefined ? {} : {info_path: context.infoPath}),
        ...(context.localRuntimeIdentity === undefined
          ? {} : {runtime_identity: context.localRuntimeIdentity}) }),
    ],
    [
      "runtime.shutdown",
      () => {
        context.requestShutdown();
        return { stopped: true };
      },
    ],
    [
      "turn_journal.inspect",
      lazyHandler(() => import("./turn_driver/turn_journal.ts"), ({interpretTurnJournal}) => (params) => interpretTurnJournal(turnJournalInspectionRequest(params))),
    ],
    ["host_failure.retry", lazyHandler(() => import("./turn_driver/host_failure.ts"), ({hostFailureRetryRequest}) => hostFailureRetryRequest)],
    ["host_failure.record", lazyHandler(() => import("./turn_driver/host_failure.ts"), ({hostFailureRecordRequest}) => hostFailureRecordRequest)],
    ["host_failure.observe", lazyHandler(() => import("./turn_driver/host_failure.ts"), ({hostFailureObservationRequest}) => hostFailureObservationRequest)],
    ["turn.controller", lazyHandler(() => import("./turn_driver/loop_controller.ts"), ({controllerRequest}) => controllerRequest)],
    ["turn.codex_role_context", lazyHandler(() => import("./turn_driver/turn_journal.ts"),
      ({resolveCodexRoleConfiguration}) => (params) => {
        const request = requiredObject(params, "turn.codex_role_context params");
        return resolveCodexRoleConfiguration(request.predecessor, request.requested, request.operator_input);
      })],
    ["turn_journal.write", lazyHandler(() => import("./turn_driver/turn_journal_effects.ts"), ({commitTurnJournal}) => commitTurnJournal)],
    ["turn_journal.confirm", lazyHandler(() => import("./turn_driver/turn_journal_effects.ts"), ({confirmTurnJournal}) => confirmTurnJournal)],
    ["turn_journal.controller_input", lazyHandler(() => import("./turn_driver/controller_input.ts"), ({queueControllerInput}) => queueControllerInput)],
    ["turn_journal.controller_input.advance", lazyHandler(() => import("./turn_driver/controller_input.ts"), ({advanceControllerInput}) => advanceControllerInput)],
    ["turn_journal.controller_input.project", lazyHandler(() => import("./turn_driver/controller_input.ts"), ({projectControllerInput}) => projectControllerInput)],
    ["turn_journal.find_settlement", lazyHandler(() => import("./turn_driver/turn_journal_query.ts"), ({findTurnJournalBySettlement}) => findTurnJournalBySettlement)],
    ["turn_journal.find_instance", lazyHandler(() => import("./turn_driver/turn_journal_query.ts"), ({findTurnJournalByInstance}) => findTurnJournalByInstance)],
    ["turn_journal.find_instances", lazyHandler(() => import("./turn_driver/turn_journal_query.ts"), ({findTurnJournalsByInstance}) => findTurnJournalsByInstance)],
    ["turn_journal.observed_capabilities", lazyHandler(() => import("./turn_driver/turn_journal_query.ts"), ({readTurnJournalCapabilities}) => readTurnJournalCapabilities)],
    ["todo.priority.plan", lazyHandler(() => import("./todos/priority.ts"), ({evaluateTodoPriority}) => evaluateTodoPriority)],
    ["todo.read", lazyHandler(() => import("./todos/read_transport.ts"), ({readTodoRuntime}) => readTodoRuntime)],
    ["todo.authority_head.verify", lazyHandler(() => import("./todos/read_transaction.ts"), ({verifyCanonicalTodoAuthorityWitness}) => verifyCanonicalTodoAuthorityWitness)],
    ["capabilities.periodic_report.progress.select", lazyHandler(() => import("./capabilities/periodic_report_progress.ts"), ({selectPeriodicReportProgress}) => selectPeriodicReportProgress)],
    ["capabilities.periodic_report.approval_retry.select", lazyHandler(() => import("./capabilities/periodic_report_progress.ts"), ({selectPeriodicReportApprovalRetry}) => selectPeriodicReportApprovalRetry)],
    ["todo.succession.project", lazyHandler(() => import("./todos/succession.ts"), ({projectTodoSuccession}) => projectTodoSuccession)],
    ["todo.summary.read", lazyHandler(() => import("./todos/summary_read.ts"), ({readTodoSummary}) => readTodoSummary)],
    ["projection.envelope.seal", lazyHandler(() => import("./projection_envelope.ts"), ({sealProjectionEnvelope}) => sealProjectionEnvelope)],
    ["todo.global_readiness.project", lazyHandler(() => import("./todos/decision_scope.ts"), ({projectGlobalTodoReadiness}) => projectGlobalTodoReadiness)],
    ["todo.decision_scope.evaluate", lazyHandler(() => import("./todos/decision_scope.ts"), ({evaluateDecisionScope}) => evaluateDecisionScope)],
    ["todo.user_completion.plan", lazyHandler(() => import("./todos/user_completion.ts"), ({evaluateUserCompletion}) => evaluateUserCompletion)],
    ["agent.capability_gate.evaluate", lazyHandler(() => import("./agents/capability_gate.ts"), ({evaluateCapabilityGate}) => evaluateCapabilityGate)],
    ["agent.capability_memory", lazyHandler(() => import("./agents/capability_memory.ts"), ({agentCapabilityMemory}) => agentCapabilityMemory)],
    ["agent.supervisor.policy", lazyHandler(() => import("./agents/supervisor_policy.ts"), ({evaluateSupervisorPolicy}) => evaluateSupervisorPolicy)],
    ["benchmark.trajectory.codex-usage", lazyHandler(() => import("./capabilities/trajectory_codex_usage.ts"), ({summarizeTrajectoryCodexUsage}) => summarizeTrajectoryCodexUsage)],
    ["benchmark.trajectory.usage-comparison", lazyHandler(() => import("./capabilities/trajectory_usage_comparison.ts"), ({projectTrajectoryUsageComparison}) => projectTrajectoryUsageComparison)],
    ["benchmark.trajectory.prepare", lazyHandler(() => import("./capabilities/trajectory_assessment.ts"), ({prepareTrajectoryAssessment}) => prepareTrajectoryAssessment)],
    ["benchmark.trajectory.qualify", lazyHandler(() => import("./capabilities/trajectory_assessment.ts"), ({qualifyTrajectoryAssessment}) => qualifyTrajectoryAssessment)],
    ["benchmark.trajectory.continuation", lazyHandler(() => import("./capabilities/trajectory_assessment_continuation.ts"), ({compareTrajectoryAssessments}) => compareTrajectoryAssessments)],
    ["runtime.trajectory_hygiene.project", lazyHandler(() => import("./runtime/trajectory_hygiene_policy.ts"), ({evaluateTrajectoryHygienePolicy}) => evaluateTrajectoryHygienePolicy)],
    ["benchmark.terminal-followthrough.prepare", lazyHandler(() => import("./capabilities/benchmark_terminal_followthrough.ts"), ({prepareBenchmarkTerminalFollowthrough}) => prepareBenchmarkTerminalFollowthrough)],
    ["benchmark.cli_source_activation", lazyHandler(() => import("./capabilities/benchmark_cli_source_activation.ts"), ({qualifyCliSourceActivation}) => qualifyCliSourceActivation)],
    ["benchmark.frontier_qualification", lazyHandler(() => import("./capabilities/benchmark_frontier_qualification.ts"), ({evaluateBenchmarkFrontierQualification}) => evaluateBenchmarkFrontierQualification)],
    ["turn.memory", lazyHandler(() => import("./capabilities/turn_memory.ts"), ({turnMemory}) => turnMemory)],
    ["agent.preferences", lazyHandler(() => import("./capabilities/agent_preferences.ts"), ({agentPreferences}) => agentPreferences)],
    ["decision_context.hook", lazyHandler(() => import("./capabilities/decision_context_hook.ts"), ({decisionContextHook}) => decisionContextHook)],
    ["todo.archive.capture_dependencies", lazyHandler(() => Promise.all([import("./todos/archive_capture.ts"), import("./coordination/source_transfer.ts")]), ([{captureArchivedTodoDependencies}, {withCoordinationSourceTransfer}]) => withCoordinationSourceTransfer("todo.archive.capture_dependencies", captureArchivedTodoDependencies))],
    ["agent.management_projection.build", lazyHandler(() => import("./agents/management_projection_policy.ts"), ({projectAgentManagement}) => projectAgentManagement)],
    ["agent.management_projection.goals", lazyHandler(() => import("./agents/management_projection_policy.ts"), ({projectAgentGoals}) => projectAgentGoals)],
    ["agent.management_projection.registered_ids", lazyHandler(() => import("./agents/management_projection_policy.ts"), ({projectRegisteredAgentIds}) => projectRegisteredAgentIds)],
    ["agent.material_handoff.project_frontier", lazyHandler(() => import("./agents/management_projection_policy.ts"), ({handleProjectMaterialFrontierForHandoff}) => handleProjectMaterialFrontierForHandoff)],
    ["agent.material_handoff.build_note_v1", lazyHandler(() => import("./agents/management_projection_policy.ts"), ({handleBuildMaterialHandoffNoteV1}) => handleBuildMaterialHandoffNoteV1)],
    ["coordination.source.project", lazyHandler(() => Promise.all([import("./coordination/source_projection.ts"), import("./coordination/source_transfer.ts")]), ([{projectCoordinationSource}, {withCoordinationSourceTransfer}]) => withCoordinationSourceTransfer("coordination.source.project", projectCoordinationSource))],
    ["coordination.source.inspect", lazyHandler(() => Promise.all([import("./coordination/cold_source_inspection.ts"), import("./coordination/source_transfer.ts")]), ([{inspectColdCoordinationSource}, {withCoordinationSourceTransfer}]) => withCoordinationSourceTransfer("coordination.source.inspect", inspectColdCoordinationSource))],
    ["coordination.source.inspect_storage", lazyHandler(() => Promise.all([import("./coordination/cold_source_inspection.ts"), import("./coordination/source_transfer.ts")]), ([{inspectColdCoordinationStorage}, {withCoordinationSourceTransfer}]) => withCoordinationSourceTransfer("coordination.source.inspect_storage", inspectColdCoordinationStorage))],
    ["todo.creation_scope.plan", lazyHandler(() => import("./todos/creation_scope.ts"), ({planTodoCreationScope}) => planTodoCreationScope)],
    ["todo.authoring_scope.plan", lazyHandler(() => import("./todos/authoring_scope.ts"), ({planTodoAuthoringScope}) => planTodoAuthoringScope)],
    ["todo.contract_diagnostics.evaluate", lazyHandler(() => import("./todos/authoring_scope.ts"), ({evaluateTodoContractDiagnostics}) => evaluateTodoContractDiagnostics)],
    ["todo.terminal.decide", lazyHandler(() => import("./coordination/todo_lifecycle_decision.ts"), ({evaluateCoordinationTodoTerminalDecision}) => evaluateCoordinationTodoTerminalDecision)],
    ["todo.mutation.decide", lazyHandler(() => import("./coordination/todo_lifecycle_decision.ts"), ({evaluateCoordinationTodoMutationDecision}) => evaluateCoordinationTodoMutationDecision)],
    ["todo.ownership_gate.decide", lazyHandler(() => import("./coordination/todo_lifecycle_decision.ts"), ({evaluateTodoOwnershipGate}) => evaluateTodoOwnershipGate)],
    ["todo.archive.select", lazyHandler(() => import("./coordination/todo_archive_selection.ts"), ({evaluateCoordinationTodoArchiveSelection}) => evaluateCoordinationTodoArchiveSelection)],
    ["todo.successor.derive", lazyHandler(() => import("./coordination/todo_successor_derivation.ts"), ({evaluateCoordinationTodoSuccessorDerivation}) => evaluateCoordinationTodoSuccessorDerivation)],
    ["todo.resume_condition.normalize", lazyHandler(() => import("./todos/resume_condition.ts"), ({normalizeTodoResumeWhen}) => normalizeTodoResumeWhen)],
    ["todo.resume_condition.evaluate", lazyHandler(() => import("./todos/resume_condition.ts"), ({evaluateTodoResumeConditionsFromSource}) => evaluateTodoResumeConditionsFromSource)],
    ["goal.fallback_disposition.project", lazyHandler(() => import("./goals/goal_frontier/fallback_disposition.ts"), ({projectFallbackDisposition}) => projectFallbackDisposition)],
    ["goal.replan_rules.evaluate", lazyHandler(() => import("./goals/goal_frontier/replan_rules_policy.ts"), ({evaluateGoalFrontierReplanRules}) => evaluateGoalFrontierReplanRules)],
    ["todo.pr_wait_observation.plan", lazyHandler(() => import("./todos/pr_wait_observation.ts"), ({planPrWaitObservationsFromSource}) => planPrWaitObservationsFromSource)],
    ["todo.resume_planning.project", lazyHandler(() => import("./todos/resume_planning.ts"), ({projectTodoResumePlanning}) => projectTodoResumePlanning)],
    ["todo.quota_planning.project", lazyHandler(
      () => Promise.all([import("./todos/quota_selection.ts"), import("./todos/read_transaction.ts")]),
      ([{projectTodoQuotaPlanning}, {projectCanonicalQuotaBatch}]) =>
        (params) => params?.schema_version === "todo_quota_planning_batch_v0"
          ? projectCanonicalQuotaBatch(params)
          : projectTodoQuotaPlanning(params),
    )],
    ["todo.frontier_revision.project", lazyHandler(() => import("./todos/frontier_revision.ts"), ({projectAdvancementFrontier}) => projectAdvancementFrontier)],
    ["goal.long_todo_chain.evaluate", lazyHandler(() => import("./todos/frontier_revision.ts"), ({evaluateLongTodoChain}) => evaluateLongTodoChain)],
    ["scheduler.state_transition.evaluate", lazyHandler(() => import("./scheduler/state_transition_rules.ts"), ({evaluateSchedulerStateTransition}) => evaluateSchedulerStateTransition)],
    ["scheduler.automation_liveness.evaluate", lazyHandler(() => import("./scheduler/automation_liveness_policy.ts"), ({evaluateAutomationLivenessPolicy}) => evaluateAutomationLivenessPolicy)],
    ["scheduler.hint.project", lazyHandler(() => import("./scheduler/hint.ts"), ({projectSchedulerHint}) => projectSchedulerHint)],
    ["quota.spend_ceiling.manage", lazyHandler(() => import("./quota/spend_ceiling.ts"), ({manageSpendCeiling}) => manageSpendCeiling)],
    ["quota.automation_cadence.manage", lazyHandler(() => import("./quota/automation_cadence.ts"), ({manageAutomationCadence}) => manageAutomationCadence)],
    ["quota.automation_cadence.admit", lazyHandler(() => import("./quota/automation_cadence.ts"), ({admitAutomationStart}) => admitAutomationStart)],
    ["quota.automation_cadence.confirm_start", lazyHandler(() => import("./quota/automation_cadence.ts"), ({confirmAutomationStart}) => confirmAutomationStart)],
    ["scheduler.state.evaluate", lazyHandler(() => import("./scheduler/state_store.ts"), ({evaluateSchedulerStateOperation}) => evaluateSchedulerStateOperation)],
    ["scheduler.state.load", lazyHandler(() => import("./scheduler/state_store.ts"), ({loadSchedulerState}) => loadSchedulerState)],
    ["scheduler.state.write", lazyHandler(() => import("./scheduler/state_store.ts"), ({writeSchedulerState}) => writeSchedulerState)],
    ["turn.delivery_route.evaluate", lazyHandler(() => import("./turn_driver/delivery_continuity.ts"), ({evaluateDeliveryRoute}) => evaluateDeliveryRoute)],
    ["work_item.action_portfolio.project", lazyHandler(() => import("./work_items/action_portfolio.ts"), ({projectQuotaActionPortfolio}) => projectQuotaActionPortfolio)],
    ["work_item.action_selection.qualify", lazyHandler(() => import("./work_items/action_portfolio.ts"), ({qualifyActionSelection}) => qualifyActionSelection)],
    ["work_item.action_selection.admission.project", lazyHandler(() => import("./work_items/action_selection_admission.ts"), ({projectCurrentActionSelectionAdmission}) => projectCurrentActionSelectionAdmission)],
    ["work_item.action_selection.recovery.project", lazyHandler(() => import("./work_items/action_selection_admission.ts"), ({projectActionSelectionRecovery}) => projectActionSelectionRecovery)],
    [
      "work_item.action_selection.reconcile_retained",
      lazyHandler(() => import("./work_items/action_portfolio.ts"), ({reconcileRetainedActionSelection}) => reconcileRetainedActionSelection),
    ],
    ["todo.context.page", lazyHandler(() => import("./todos/context_projection.ts"), ({projectTodoContextPage}) => projectTodoContextPage)],
    ["todo.markdown.render", lazyHandler(() => import("./todos/markdown_policy.ts"), ({evaluateTodoMarkdownRender}) => evaluateTodoMarkdownRender)],
    ["manager.discovery.project", lazyHandler(() => import("../capabilities/manager_context/discovery_projection.ts"), ({projectAgentDiscovery}) => projectAgentDiscovery)],
    ["work_item.task_graph.status", lazyHandler(() => import("./work_items/task_graph.ts"), ({projectStatusTaskGraph}) => projectStatusTaskGraph)],
    ["work_item.task_graph.goal_topology", lazyHandler(() => import("./work_items/task_graph.ts"), ({projectGoalTaskMap}) => projectGoalTaskMap)],
    ["work_item.refresh_recommendation.resolve", lazyHandler(() => import("./work_items/refresh_recommendation.ts"), ({resolveRefreshRecommendation}) => resolveRefreshRecommendation)],
    ["work_item.refresh_recommendation.lane", lazyHandler(() => import("./work_items/refresh_recommendation.ts"), ({resolveLaneRecommendation}) => resolveLaneRecommendation)],
    ["work_item.delivery_history.project", lazyHandler(() => import("./work_items/delivery_history.ts"), ({projectDeliveryHistory}) => projectDeliveryHistory)],
    ["work_item.delivery_response.project", lazyHandler(() => import("./work_items/delivery_history.ts"), ({projectDeliveryResponseFromSource}) => projectDeliveryResponseFromSource)],
    ["work_item.delivery_claim.validate", lazyHandler(() => import("./work_items/delivery_outcome.ts"), ({validateDeliveryClaim}) => validateDeliveryClaim)],
    ["work_item.autonomous_replan_ack_history.project", lazyHandler(() => import("./work_items/autonomous_replan_ack_history_policy.ts"), ({evaluateAutonomousReplanAckHistoryPolicy}) => evaluateAutonomousReplanAckHistoryPolicy)],
    ["work_item.goal_route_hint.project", lazyHandler(() => import("./work_items/goal_route_hint_policy.ts"), ({projectGoalRouteHint}) => projectGoalRouteHint)],
    ["work_item.attention_routing.evaluate", lazyHandler(() => import("./work_items/attention_routing_policy.ts"), ({evaluateAttentionRoutingPolicy}) => evaluateAttentionRoutingPolicy)],
    ["goal.vision_checkpoint.evaluate", lazyHandler(() => import("./goals/vision_checkpoint.ts"), ({buildVisionCheckpoint}) => buildVisionCheckpoint)],
    ["goal.checkpoint_read_context.resolve", lazyHandler(() => import("./goals/checkpoint_authority.ts"), ({resolveCheckpointReadContext}) => resolveCheckpointReadContext)],
    ["goal.checkpoint_read_context.commit", lazyHandler(() => import("./goals/checkpoint_commit.ts"), ({commitCheckpoint}) => commitCheckpoint)],
    ["goal.checkpoint_read_context.inspect_replay", lazyHandler(() => import("./goals/checkpoint_commit.ts"), ({inspectCheckpointReplay}) => inspectCheckpointReplay)],
    ["goal.vision_wait.project", lazyHandler(() => import("./goals/vision_wait_coverage.ts"), ({projectGoalVisionWaitState}) => projectGoalVisionWaitState)],
    ["goal.shared_goal_alignment.project", lazyHandler(() => import("./goals/shared_goal_alignment.ts"), ({projectSharedGoalAlignment}) => projectSharedGoalAlignment)],
    ["goal.shared_goal_alignment.read", lazyHandler(() => import("./goals/shared_goal_governance_runtime.ts"), ({readSharedGoalAlignmentRuntime}) => readSharedGoalAlignmentRuntime)],
    ["goal.shared_goal_work_source.read", lazyHandler(() => import("./goals/shared_goal_governance_runtime.ts"), ({readSharedGoalWorkSourceRuntime}) => readSharedGoalWorkSourceRuntime)],
    ["goal.peer_coordination_digest.project", lazyHandler(() => import("./goals/peer_coordination_digest.ts"), ({projectPeerCoordinationDigest}) => projectPeerCoordinationDigest)],
    ["goal.operator_actions.project", lazyHandler(() => import("./goals/operator_actions.ts"), ({projectGoalOperatorActions}) => projectGoalOperatorActions)],
    ["goal.activation.migrate", lazyHandler(() => import("./goals/activation_migration.ts"), ({migrateGoalActivationMetadata}) => migrateGoalActivationMetadata)],
    ["goal.amendment.execute", lazyHandler(() => import("./goals/goal_amendment_authority.ts"), ({goalAmendmentLocal}) => goalAmendmentLocal)],
    ["goal.direction.execute", lazyHandler(() => import("./goals/direction_authority.ts"), ({directionLocal}) => directionLocal)],
    ["goal.amendment_proposal.admit", lazyHandler(() => import("./goals/goal_amendment_proposal.ts"), ({admitGoalAmendmentProposal}) => admitGoalAmendmentProposal)],
    ["goal.amendment_proposal.submit", lazyHandler(() => import("./goals/shared_goal_governance_runtime.ts"), ({submitGoalAmendmentProposalRuntime}) => submitGoalAmendmentProposalRuntime)],
    ["goal.amendment_proposal.journal", lazyHandler(() => import("./goals/shared_goal_governance_runtime.ts"), ({readGoalAmendmentProposalJournalRuntime}) => readGoalAmendmentProposalJournalRuntime)],
    ["goal.source_session.bind.decide", lazyHandler(() => import("./goals/source_session_lifetime.ts"), ({decideProjectSessionBind}) => decideProjectSessionBind)],
    ["goal.source_session.unbind.decide", lazyHandler(() => import("./goals/source_session_lifetime.ts"), ({decideProjectSessionUnbind}) => decideProjectSessionUnbind)],
    ["goal.thread_binding.route.decide", lazyHandler(() => import("./goals/thread_binding_route.ts"), ({decideThreadBindingRoute}) => decideThreadBindingRoute)],
    ["goal.agent_registration.route.decide", lazyHandler(() => import("./goals/thread_binding_route.ts"), ({decideAgentRegistrationRoute}) => decideAgentRegistrationRoute)],
    ["goal.source_session.recreate.decide", lazyHandler(() => import("./goals/source_session_lifetime.ts"), ({decideGoalRecreation}) => decideGoalRecreation)],
    ["goal.source_session.turn_effect.admit", lazyHandler(() => import("./goals/source_session_lifetime.ts"), ({decideSourceTurnEffectAdmission}) => decideSourceTurnEffectAdmission)],
    ["goal.source_session.turn_effect.resolve_absent", lazyHandler(() => import("./goals/source_session_lifetime.ts"), ({decideSourceTurnEffectAbsentResolution}) => decideSourceTurnEffectAbsentResolution)],
    ["goal.source_session.turn_effect.release", lazyHandler(() => import("./goals/source_session_lifetime.ts"), ({decideSourceTurnEffectRelease}) => decideSourceTurnEffectRelease)],
    ["goal.source_session.turn_effect.gate", lazyHandler(() => import("./goals/source_session_lifetime.ts"), ({decideSourceTurnEffectGate}) => decideSourceTurnEffectGate)],
    ["goal.first_party_host_runtime.decide", lazyHandler(() => import("./goals/first_party_host_runtime.ts"), ({decideFirstPartyHostRuntime}) => decideFirstPartyHostRuntime)],
    ["goal.chat_session.lifecycle.decide", lazyHandler(() => import("./goals/chat_session_lifecycle.ts"), ({decideChatSessionLifecycle}) => decideChatSessionLifecycle)],
    ["goal.task.validation_plan", lazyHandler(() => import("./goals/task_validation_plan.ts"), ({canonicalTaskValidationPlan}) => canonicalTaskValidationPlan)],
    ["goal.task.creation_selection", lazyHandler(() => import("./goals/task_validation_plan.ts"), ({originalCreationTaskSelection}) => originalCreationTaskSelection)],
    ["goal.creation.execution.normalize", lazyHandler(() => import("./goals/creation_execution_review.ts"), ({normalizeGoalCreationExecution}) => normalizeGoalCreationExecution)],
    ["goal.creation.execution_request.prepare", lazyHandler(() => import("./goals/creation_execution.ts"), ({prepareGoalCreationExecutionRequest}) => prepareGoalCreationExecutionRequest)],
    ["goal.creation.execution_request", lazyHandler(() => import("./goals/creation_execution.ts"), ({projectGoalCreationExecutionRequest}) => projectGoalCreationExecutionRequest)],
    ["goals.goal_channel_projection.policy", lazyHandler(() => import("./goals/goal_channel_projection_policy.ts"), ({evaluateGoalChannelProjectionPolicy}) => evaluateGoalChannelProjectionPolicy)],
    ["status.diagnose_projection.project", lazyHandler(() => import("./status/diagnose_projection_policy.ts"), ({evaluateDiagnoseProjectionPolicy}) => evaluateDiagnoseProjectionPolicy)],
    ["goal.acceptance.oracle.plan", lazyHandler(() => import("./goals/acceptance_oracle.ts"), ({planAcceptanceOracle}) => planAcceptanceOracle)],
    ["goal.acceptance.oracle.observe", lazyHandler(() => import("./goals/acceptance_oracle.ts"), ({observeAcceptanceOracles}) => observeAcceptanceOracles)],
    ["goal.acceptance.handoff", lazyHandler(() => import("./goals/acceptance_authority.ts"), ({handoffLocalGoalAcceptanceOutcomes}) => handoffLocalGoalAcceptanceOutcomes)],
    ["goal.acceptance.refine", lazyHandler(() => import("./goals/acceptance_authority.ts"), ({refineLocalGoalAcceptanceOutcome}) => refineLocalGoalAcceptanceOutcome)],
    ["goal.acceptance.objective", lazyHandler(() => import("./goals/acceptance_authority.ts"), ({updateLocalGoalObjective}) => updateLocalGoalObjective)],
    ["goal.acceptance.inspect", lazyHandler(() => import("./goals/acceptance_authority.ts"), ({inspectLocalGoalAcceptance}) => inspectLocalGoalAcceptance)],
    ["goal.acceptance.configure", lazyHandler(() => import("./goals/acceptance_authority.ts"), ({commitLocalGoalAcceptance}) => commitLocalGoalAcceptance)],
    ["goal.acceptance.verify.commit", lazyHandler(() => import("./goals/acceptance_authority.ts"), ({commitLocalGoalAcceptanceVerification}) => commitLocalGoalAcceptanceVerification)],
    ["goal.acceptance.lifecycle.transition", lazyHandler(() => import("./goals/acceptance_authority.ts"), ({commitLocalGoalAcceptanceLifecycleTransition}) => commitLocalGoalAcceptanceLifecycleTransition)],
    ["goal.acceptance.tree", lazyHandler(() => import("./goals/acceptance_authority.ts"), ({mutateLocalGoalAcceptanceTree}) => mutateLocalGoalAcceptanceTree)],
    ["goal.lifecycle_board.project", lazyHandler(() => import("./goals/lifecycle_board_policy.ts"), ({evaluateGoalLifecycleBoardPolicy}) => evaluateGoalLifecycleBoardPolicy)],
    ["goal.orphaned_state.evaluate", lazyHandler(() => import("./goals/orphaned_goal_state_policy.ts"), ({evaluateOrphanedGoalStatePolicy}) => evaluateOrphanedGoalStatePolicy)],
    ["agent.delivery_workspace.evaluate", lazyHandler(() => import("./agents/delivery_workspace.ts"), ({evaluateDeliveryWorkspace}) => evaluateDeliveryWorkspace)],
    [
      "quota.delivery_workspace_causality.evaluate",
      lazyHandler(() => import("./quota/settlement_workspace_causality.ts"), ({evaluateDeliveryWorkspaceCausality}) => evaluateDeliveryWorkspaceCausality),
    ],
    [
      "quota.slot_preview.evaluate",
      lazyHandler(() => import("./quota/slot_preview_policy.ts"), ({evaluateSlotPreviewPolicy}) => evaluateSlotPreviewPolicy),
    ],
    [
      "quota.blocked_transition_notice.evaluate",
      lazyHandler(
        () => import("./quota/blocked_transition_notice_policy.ts"),
        ({evaluateBlockedTransitionNoticePolicy}) => evaluateBlockedTransitionNoticePolicy,
      ),
    ],
    ["quota.spend.commit", lazyHandler(() => import("./quota/spend_commit.ts"), ({evaluateQuotaSpendCommit}) => evaluateQuotaSpendCommit)],
    ["quota.void.commit", lazyHandler(() => import("./quota/void_commit.ts"), ({evaluateQuotaVoidCommit}) => evaluateQuotaVoidCommit)],
    ["quota.settlement.read", lazyHandler(() => import("./quota/settlement_readback.ts"), ({readQuotaSettlement}) => readQuotaSettlement)],
    ["quota.causal_wait_lease.retire", lazyHandler(() => import("./quota/causal_wait_lease_retirement.ts"), ({retireSettledCausalWaitLease}) => retireSettledCausalWaitLease)],
    ["quota.execution_loss_closeout.commit", lazyHandler(() => import("./quota/execution_loss_closeout.ts"), ({commitExecutionLossCloseout}) => commitExecutionLossCloseout)],
    ["quota.side_effect_free_turn_archival.commit", lazyHandler(() => import("./quota/side_effect_free_turn_archival.ts"), ({commitSideEffectFreeTurnArchival}) => commitSideEffectFreeTurnArchival)],
    ["quota.heartbeat_receipt.select", lazyHandler(() => import("./quota/heartbeat_receipt_identity.ts"), ({projectHeartbeatReceiptSelection}) => projectHeartbeatReceiptSelection)],
    ["quota.heartbeat_receipt.plan", lazyHandler(() => import("./quota/heartbeat_receipt_policy.ts"), ({planHeartbeatReceipt}) => planHeartbeatReceipt)],
    [
      "quota.prior_host_turn_closeout.preflight",
      lazyHandler(() => import("./quota/unsettled_host_turn_recovery.ts"), ({preflightPriorHostTurnCloseout}) => preflightPriorHostTurnCloseout),
    ],
    [
      "quota.unsettled_host_turn_recovery.read",
      lazyHandler(() => import("./quota/unsettled_host_turn_recovery.ts"), ({readUnsettledHostTurnRecovery}) => readUnsettledHostTurnRecovery),
    ],
    ["turn.measure_ordinary_tokens", lazyHandler(() => import("./measure-adapter.ts"), ({measure}) => measure)],
    ["quota.turn_envelope.evaluate", lazyHandler(() => import("./quota/turn_envelope.ts"), ({evaluateTurnEnvelope}) => evaluateTurnEnvelope)],
    ["quota.heartbeat_guidance.build", lazyHandler(() => import("./quota/heartbeat_guidance_policy.ts"), ({buildHeartbeatRecommendationPolicy}) => buildHeartbeatRecommendationPolicy)],
    ["quota.heartbeat_guidance.action_selection_recovery", lazyHandler(() => import("./quota/heartbeat_guidance_policy.ts"), ({buildActionSelectionRecoveryRecommendationPolicy}) => buildActionSelectionRecoveryRecommendationPolicy)],
    ["quota.cooldown", lazyHandler(() => import("./quota/run_decision.ts"), ({quotaCooldownRequest}) => quotaCooldownRequest)],
    ["quota.run_decision", lazyHandler(() => import("./quota/run_decision.ts"), ({admitQuotaRunDecision}) => admitQuotaRunDecision)],
    ["quota.workspace_guard_stall.evaluate", lazyHandler(() => import("./quota/workspace_guard_stall.ts"), ({evaluateWorkspaceGuardStall}) => evaluateWorkspaceGuardStall)],
    ["quota.scoped_override.project", lazyHandler(() => import("./quota/scoped_override.ts"), ({projectScopedOverride}) => projectScopedOverride)],
    ["task_lease.acquire.native", lazyHandler(() => import("./work_items/task_lease_acquire.ts"), ({executeTaskLeaseAcquire}) => executeTaskLeaseAcquire)],
    ["task_lease.inspect.native", lazyHandler(() => import("./work_items/task_lease_inspection.ts"), ({inspectTaskLease}) => inspectTaskLease)],
    ["task_lease.lifecycle.native", lazyHandler(() => import("./work_items/task_lease_lifecycle.ts"), ({executeTaskLeaseLifecycle}) => executeTaskLeaseLifecycle)],
    ["coordination.runtime_shadow.bootstrap", lazyHandler(() => Promise.all([import("./coordination/runtime_shadow.ts"), import("./coordination/source_transfer.ts")]), ([{bootstrapCoordinationRuntimeShadow}, {withCoordinationSourceTransfer}]) => withCoordinationSourceTransfer("coordination.runtime_shadow.bootstrap", bootstrapCoordinationRuntimeShadow))],
    ["coordination.runtime_shadow.commit", lazyHandler(() => Promise.all([import("./coordination/runtime_shadow.ts"), import("./coordination/source_transfer.ts")]), ([{commitCoordinationRuntimeShadow}, {withCoordinationSourceTransfer}]) => withCoordinationSourceTransfer("coordination.runtime_shadow.commit", commitCoordinationRuntimeShadow))],
    ["coordination.runtime_shadow.inspect", lazyHandler(() => Promise.all([import("./coordination/runtime_shadow.ts"), import("./coordination/source_transfer.ts")]), ([{inspectCoordinationRuntimeShadow}, {withCoordinationSourceTransfer}]) => withCoordinationSourceTransfer("coordination.runtime_shadow.inspect", inspectCoordinationRuntimeShadow))],
    ["coordination.runtime_shadow.qualify", lazyHandler(() => Promise.all([import("./coordination/runtime_shadow.ts"), import("./coordination/source_transfer.ts")]), ([{qualifyCoordinationRuntimeShadow}, {withCoordinationSourceTransfer}]) => withCoordinationSourceTransfer("coordination.runtime_shadow.qualify", qualifyCoordinationRuntimeShadow))],
    [
      "coordination.runtime_shadow.todo_read_candidate",
      lazyHandler(() => Promise.all([import("./coordination/runtime_shadow.ts"), import("./coordination/source_transfer.ts")]), ([{readCoordinationRuntimeShadowTodoCandidate}, {withCoordinationSourceTransfer}]) => withCoordinationSourceTransfer("coordination.runtime_shadow.todo_read_candidate", readCoordinationRuntimeShadowTodoCandidate)),
    ],
    ["coordination.runtime_shadow.rollback", lazyHandler(() => Promise.all([import("./coordination/runtime_shadow.ts"), import("./coordination/source_transfer.ts")]), ([{rollbackCoordinationRuntimeShadow}, {withCoordinationSourceTransfer}]) => withCoordinationSourceTransfer("coordination.runtime_shadow.rollback", rollbackCoordinationRuntimeShadow))],
    ["coordination.local_authority.promote", lazyHandler(() => import("./coordination/local_authority_runtime.ts"), ({promoteLocalCoordinationAuthority}) => promoteLocalCoordinationAuthority)],
    ["coordination.authority_archive.manage", lazyHandler(() => import("./coordination/local_authority_archive.ts"), ({manageLocalAuthorityArchive}) => manageLocalAuthorityArchive)],
    ["configuration.backup", lazyHandler(() => import("./configuration_backup.ts"), ({configurationBackupOperation}) => configurationBackupOperation)],
    ["runtime.checkpoint_artifacts", lazyHandler(() => import("./runtime/checkpoint_artifacts.ts"), ({checkpointArtifacts}) => checkpointArtifacts)],
    ["runtime.reward_rendering.project", lazyHandler(() => import("./runtime/reward_rendering_policy.ts"), ({evaluateRewardRenderingPolicy}) => evaluateRewardRenderingPolicy)],
    ["runtime.run_context_retention.project", lazyHandler(() => import("./runtime/run_context_retention_policy.ts"), ({evaluateRunContextRetentionPolicy}) => evaluateRunContextRetentionPolicy)],
    ["state.recovery.archive.verify", lazyHandler(() => import("./state_recovery.ts"), ({verifyStateRecoveryArchive}) => verifyStateRecoveryArchive)],
    ["state.recovery.manifest.verify", lazyHandler(() => import("./state_recovery.ts"), ({verifyStateRecoveryManifest}) => verifyStateRecoveryManifest)],
    ["state.recovery.audit.readback", lazyHandler(() => import("./state_recovery.ts"), ({verifySavedStateRecoveryAudit}) => verifySavedStateRecoveryAudit)],
    ["coordination.sqlite_backup.snapshot", lazyHandler(() => import("./coordination/sqlite_backup.ts"), ({snapshotSqliteBackup}) => snapshotSqliteBackup)],
    ["coordination.authority_backup.capture", lazyHandler(() => import("./coordination/authority_backup.ts"), ({captureAuthorityBackup}) => captureAuthorityBackup)],
    ["coordination.local_authority.new_goal_storage", lazyHandler(() => import("./coordination/local_authority_defaults.ts"), ({manageNewGoalStorage}) => manageNewGoalStorage)],
    ["coordination.local_authority.promotion_review", lazyHandler(() => Promise.all([import("./coordination/local_authority_runtime.ts"), import("./coordination/source_transfer.ts")]), ([{reviewLocalCoordinationAuthorityPromotion}, {withCoordinationSourceTransfer}]) => withCoordinationSourceTransfer("coordination.local_authority.promotion_review", reviewLocalCoordinationAuthorityPromotion))],
    ["coordination.local_authority.promotion_reviewed", lazyHandler(() => import("./coordination/local_authority_runtime.ts"), ({executeReviewedCoordinationPromotion}) => executeReviewedCoordinationPromotion)],
    ["coordination.local_authority.todo_continuation", lazyHandler(() => import("./coordination/local_authority_runtime.ts"), ({continueLocalTodo}) => continueLocalTodo)],
    ["coordination.local_authority.todo_claim", lazyHandler(() => import("./coordination/local_authority_runtime.ts"), ({claimLocalCoordinationTodo}) => claimLocalCoordinationTodo)],
    ["coordination.local_authority.todo_create", lazyHandler(() => import("./coordination/local_authority_runtime.ts"), ({createLocalCoordinationTodo}) => createLocalCoordinationTodo)],
    ["work_items.team_plan.preview", lazyHandler(() => import("./work_items/team_plan.ts"), ({previewTeamPlan}) => previewTeamPlan)],
    ["work_items.team_plan.plan", lazyHandler(() => import("./work_items/team_plan.ts"), ({planTeamTransaction}) => planTeamTransaction)],
    ["work_items.team_plan.identity", lazyHandler(() => import("./work_items/team_plan.ts"), ({teamTransactionIdentity}) => value => teamTransactionIdentity(requiredObject(value, "team plan request")))],
    ["work_items.team_plan.commit", lazyHandler(() => import("./work_items/team_plan_authority.ts"), ({commitLocalTeamPlan}) => commitLocalTeamPlan)],
    ["coordination.local_authority.todo_update", lazyHandler(() => import("./coordination/local_authority_runtime.ts"), ({updateLocalCoordinationTodo}) => updateLocalCoordinationTodo)],
    ["coordination.local_authority.monitor_poll", lazyHandler(() => import("./coordination/local_authority_runtime.ts"), ({pollLocalCoordinationMonitor}) => pollLocalCoordinationMonitor)],
    ["coordination.local_authority.handoff_mode_set", lazyHandler(() => import("./coordination/handoff_mode_runtime.ts"), ({setLocalHandoffMode}) => setLocalHandoffMode)],
    ["coordination.local_authority.handoff_mode_migrate", lazyHandler(() => import("./coordination/handoff_mode_runtime.ts"), ({migrateLocalHandoffMode}) => migrateLocalHandoffMode)],
    ["coordination.local_authority.todo_terminal", lazyHandler(() => import("./coordination/local_authority_runtime.ts"), ({terminalLifecycleLocalCoordinationTodo}) => terminalLifecycleLocalCoordinationTodo)],
    ["coordination.local_authority.todo_archive", lazyHandler(() => import("./coordination/local_authority_runtime.ts"), ({archiveLocalCoordinationTodos}) => archiveLocalCoordinationTodos)],
    ["coordination.local_authority.todo_archive_ack", lazyHandler(() => import("./coordination/local_authority_runtime.ts"), ({acknowledgeLocalCoordinationTodoArchive}) => acknowledgeLocalCoordinationTodoArchive)],
    ["coordination.local_authority.todo_read", lazyHandler(() => import("./coordination/local_authority_read.ts"), ({readLocalCoordinationTodo}) => readLocalCoordinationTodo)],
    ["coordination.local_authority.todo_commit_current", lazyHandler(() => import("./coordination/local_authority_read.ts"), ({readLocalCoordinationTodoCommitCurrent}) => readLocalCoordinationTodoCommitCurrent)],
    ["agent.directory.policy", lazyHandler(() => import("./agents/directory_policy.ts"), ({evaluateAgentDirectoryPolicy}) => evaluateAgentDirectoryPolicy)],
    ["agents.scope.evaluate", lazyHandler(() => import("./agents/agent_scope_policy.ts"), ({evaluateAgentScopePolicy}) => evaluateAgentScopePolicy)],
    ["agents.profile.patch_preferences", lazyHandler(() => import("./agents/routing_preferences.ts"), ({projectAgentPreferencePatch}) => projectAgentPreferencePatch)],
    ["coordination.local_authority.operation_receipt", lazyHandler(() => import("./coordination/local_authority_read.ts"), ({readLocalCoordinationOperationReceipt}) => readLocalCoordinationOperationReceipt)],
    ["coordination.local_authority.todo_source", lazyHandler(() => import("./coordination/local_authority_read.ts"), ({readLocalCoordinationTodoSource}) => readLocalCoordinationTodoSource)],
    ["coordination.local_authority.ownership_observation", lazyHandler(() => import("./coordination/local_authority_runtime.ts"), ({observeLocalCoordinationOwnership}) => observeLocalCoordinationOwnership)],
    ["coordination.local_authority.todo_snapshot_page", lazyHandler(() => import("./coordination/canonical_snapshot_page.ts"), ({readCanonicalSnapshotPage}) => readCanonicalSnapshotPage)],
    ["coordination.local_authority.todo_snapshot", lazyHandler(() => import("./coordination/canonical_snapshot_page.ts"), ({readCanonicalSnapshot}) => readCanonicalSnapshot)],
    ["coordination.local_authority.todo_list", lazyHandler(() => import("./coordination/local_authority_read.ts"), ({listLocalCoordinationTodos}) => listLocalCoordinationTodos)],
    [
      "coordination.local_authority.legacy_write_check",
      lazyHandler(() => import("./coordination/legacy_writer_fence.ts"), ({checkLegacyCoordinationWriteAllowed}) => checkLegacyCoordinationWriteAllowed),
    ],
    ["handoff.review_batch.policy", lazyHandler(() => import("./handoff/review_batch_policy.ts"), ({evaluateReviewBatchPolicy}) => evaluateReviewBatchPolicy)],
    ["task_lease.write_scopes.overlap", lazyHandler(() => import("./work_items/task_lease_acquire_decision.ts"), ({evaluateTaskLeaseWriteScopesOverlap}) => evaluateTaskLeaseWriteScopesOverlap)],
    ["quota.task_orchestration.admit", lazyHandler(() => import("./quota/adaptive_children.ts"), ({admitAdaptiveChildren}) => admitAdaptiveChildren)],
    ["quota.write_scope_coverage", lazyHandler(() => import("./work_items/task_lease_acquire_decision.ts"), ({evaluateWriteScopeCoverage}) => evaluateWriteScopeCoverage)],
    ["quota.monitor_poll.commit", lazyHandler(() => import("./quota/monitor_poll_commit.ts"), ({evaluateQuotaMonitorPollCommit}) => evaluateQuotaMonitorPollCommit)],
    ["quota.selected_todo.project", lazyHandler(() => import("./quota/selected_todo_projection_policy.ts"), ({evaluateSelectedTodoProjectionPolicy}) => evaluateSelectedTodoProjectionPolicy)],
    ["quota.stall_repair.evaluate", lazyHandler(() => import("./quota/stall_repair_policy.ts"), ({evaluateQuotaStallRepairPolicy}) => evaluateQuotaStallRepairPolicy)],
    ["presentation.global_risks.project", lazyHandler(() => import("./presentation/global_risk_read.ts"), ({projectGlobalRisks}) => projectGlobalRisks)],
    ["presentation.decision_notice.project", lazyHandler(() => import("./presentation/decision_notice.ts"), ({projectDecisionNotice}) => projectDecisionNotice)],
    ["presentation.decision_notice.validate_references", lazyHandler(() => import("./presentation/decision_notice.ts"), ({validateDecisionNoticeReferences}) => validateDecisionNoticeReferences)],
    ["presentation.global_summary.project", lazyHandler(() => import("./presentation/global_manager_read.ts"), ({projectGlobalSummary}) => projectGlobalSummary)],
    ["presentation.global_gates.project", lazyHandler(() => import("./presentation/global_manager_read.ts"), ({projectGlobalGates}) => projectGlobalGates)],
    ["presentation.goal_attention.project", lazyHandler(() => import("./presentation/goal_attention.ts"), ({projectGoalAttention}) => projectGoalAttention)],
    ["presentation.report_review.plan", lazyHandler(() => import("./presentation/report_review.ts"), ({planReportReview}) => planReportReview)],
    ["presentation.report_review.project", lazyHandler(() => import("./presentation/report_review.ts"), ({projectReportReviews}) => projectReportReviews)],
    ["presentation.goal_sources.project", lazyHandler(() => import("./presentation/goal_source_links.ts"), ({projectGoalSourceLinks}) => projectGoalSourceLinks)],
    ["presentation.goal_sources.status", lazyHandler(() => import("./presentation/goal_source_links.ts"), ({projectGoalSourceStatus}) => projectGoalSourceStatus)],
    ["presentation.goal_sources.strategies", lazyHandler(() => import("./presentation/goal_source_links.ts"), ({projectGoalSourceStrategies}) => projectGoalSourceStrategies)],
    ["presentation.goal_sources.document_plan", lazyHandler(() => import("./presentation/goal_source_links.ts"), ({planGoalSourceDocument}) => planGoalSourceDocument)],
    ["presentation.goal_sources.document", lazyHandler(() => import("./presentation/goal_source_links.ts"), ({projectGoalSourceDocument}) => projectGoalSourceDocument)],
  ["presentation.owner_attention.plan", lazyHandler(() => import("./presentation/owner_attention.ts"), ({planOwnerAttention}) => planOwnerAttention)],
  ["presentation.owner_attention.observe", lazyHandler(() => import("./presentation/owner_attention.ts"), ({observeOwnerAttention}) => observeOwnerAttention)],
  ["presentation.owner_attention.health", lazyHandler(() => import("./presentation/owner_attention.ts"), ({ownerAttentionHealth}) => ownerAttentionHealth)],
  ["presentation.owner_attention.references", lazyHandler(() => import("./presentation/owner_attention.ts"), ({ownerAttentionReferences}) => ownerAttentionReferences)],
    ["presentation.goal_attention.bound", lazyHandler(() => import("./presentation/goal_attention.ts"), ({boundGoalAttention}) => boundGoalAttention)],
    ["presentation.goal_attention.reconcile", lazyHandler(() => import("./presentation/goal_attention.ts"), ({reconcileGoalAttention}) => reconcileGoalAttention)],
    ["presentation.action_review_plan.compile", lazyHandler(() => import("./presentation/action_review_plan.ts"), ({compileActionReviewPlan}) => (params) =>
      compileActionReviewPlan(params.proposal, params.now_ms === undefined
        ? undefined : requireInteger(params.now_ms, "now_ms")))],
    ["operation.agent_executor.normalize", lazyHandler(() => import("./work_items/operation_agent_handoff.ts"), ({normalizeAgentOperationExecutor}) => normalizeAgentOperationExecutor)],
    ["operation.source_route.resolve", lazyHandler(() => import("./work_items/operation_agent_handoff.ts"), ({resolveOperationSourceRoute}) => resolveOperationSourceRoute)],
    ["operation.managed_binding.current", lazyHandler(() => import("./work_items/operation_agent_handoff.ts"), ({managedOperationBindingCurrent}) => managedOperationBindingCurrent)],
    ["operation.managed_transport.project", lazyHandler(() => import("./work_items/operation_agent_handoff.ts"), ({projectManagedOperationTransport}) => projectManagedOperationTransport)],
    ["operation.agent_handoff.actor", lazyHandler(() => import("./work_items/operation_agent_handoff.ts"), ({deriveAgentOperationActor}) => deriveAgentOperationActor)],
    ["operation.agent_handoff.plan", lazyHandler(() => import("./work_items/operation_agent_handoff.ts"), ({planAgentOperationHandoff}) => planAgentOperationHandoff)],
    ["operation.agent_handoff.inbox", lazyHandler(() => import("./work_items/operation_agent_handoff.ts"), ({projectAgentOperationInbox}) => projectAgentOperationInbox)],
    ["scheduler.monitor_batch.replay", lazyHandler(() => import("./scheduler/monitor_batch.ts"), ({replayLegacyMonitorBatch}) => replayLegacyMonitorBatch)],
    ["scheduler.monitor_target.select", lazyHandler(() => import("./scheduler/monitor_successor.ts"), ({selectMonitorTodoRequest}) => selectMonitorTodoRequest)],
    ["capabilities.issue_fix.monitor_reconciliation.plan", lazyHandler(() => import("./capabilities/issue_fix_monitor_reconciliation.ts"), ({planIssueFixMonitorReconciliation}) => planIssueFixMonitorReconciliation)],
    ["capabilities.change_scope_budget.assess", lazyHandler(() => import("./capabilities/change_scope_budget.ts"), ({assessChangeScopeBudget}) => assessChangeScopeBudget)],
    ["capabilities.change_quality.validation_gate", lazyHandler(() => import("./capabilities/change_quality_validation.ts"), ({qualifyChangeQualityValidation}) => qualifyChangeQualityValidation)],
    ["capabilities.pr_review.approval_closeout.plan", lazyHandler(() => import("./capabilities/pr_review_approval_closeout.ts"), ({planPrReviewApprovalCloseout}) => planPrReviewApprovalCloseout)],
    ["capabilities.pr_review.conclusion.select", lazyHandler(() => import("./capabilities/pr_review_approval_closeout.ts"), ({selectPrReviewConclusion}) => selectPrReviewConclusion)],
    ["capabilities.pr_review.risk_lane.classify", lazyHandler(() => import("./capabilities/pr_review_approval_closeout.ts"), ({classifyPrReviewRiskLane}) => classifyPrReviewRiskLane)],
    ["capabilities.pr_review.configuration", lazyHandler(() => import("./capabilities/pr_review_order.ts"), ({prReviewConfiguration}) => prReviewConfiguration)],
    ["capabilities.pr_review.order", lazyHandler(() => import("./capabilities/pr_review_order.ts"), ({orderPrReviewQueue}) => orderPrReviewQueue)],
    ["capabilities.goal_capability_organization.plan", lazyHandler(() => import("./capabilities/goal_capability_organization.ts"), ({planCapabilityImprovement}) => (params) => planCapabilityImprovement(params.policy, params.observation, params.scope))],
    ["material_lifecycle.plan_wave_rerank", lazyHandler(() => import("./capabilities/material_wave_ranking.ts"), ({planMaterialWaveRerank}) => planMaterialWaveRerank)],
    ["coordination.runtime_shadow.outbox_read", lazyHandler(() => import("./coordination/local_authority_shadow.ts"), ({readLocalAuthorityShadow}) => readLocalAuthorityShadow)],
    ["coordination.runtime_shadow.drain", lazyHandler(() => import("./coordination/shadow_drain.ts"), ({drainShadowOutbox}) => drainShadowOutbox)],
    ["coordination.cold_source.import", lazyHandler(() => Promise.all([import("./coordination/cold_source_import.ts"), import("./coordination/source_transfer.ts")]), ([{executeColdSourceImport}, {withCoordinationSourceTransfer}]) => withCoordinationSourceTransfer("coordination.cold_source.import", executeColdSourceImport))],
    [
      "effect.program_from_ordered_steps",
      (params) => effectProgramFromOrderedSteps(
        Array.isArray(params.ordered_steps) ? params.ordered_steps : [],
        typeof params.execution_mode === "string" ? params.execution_mode : null,
        Object.hasOwn(params, "include_raw")
          ? requireBoolean(params.include_raw, "include_raw")
          : true,
      ),
    ],
    [
      "effect.interpret_quota",
      (params) => interpretQuotaShouldRunPacket(
        asObject(params.packet),
        asObject(params.identity),
      ),
    ],
    [
      "effect.interpret_turn_result",
      (params) => interpretTurnResultPacket(
        asObject(params.packet),
        asObject(params.identity),
      ),
    ],
    [
      "governed_capability.validate_result",
      lazyHandler(() => import("./governed_capability.ts"), ({validateGovernedCapabilityResult}) => (params) => validateGovernedCapabilityResult({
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
      lazyHandler(() => import("./governed_capability.ts"), ({validateGovernedCapabilitySettlementCallback}) => (params) => validateGovernedCapabilitySettlementCallback({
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
      "quota.peer_orchestration.project",
      lazyHandler(() => import("./quota/peer_orchestration.ts"), ({projectPeerOrchestration}) => (params) => projectPeerOrchestration(params)),
    ],
    [
      "capability_hook.agent_context.describe",
      lazyHandler(() => import("./subagent_context.ts"), ({describeSubagentContext}) => () => describeSubagentContext()),
    ],
    [
      "capability_hook.agent_context.project",
      lazyHandler(() => import("./goal_agent_context.ts"), ({evaluateGoalAgentContext}) => (params) => evaluateGoalAgentContext(params)),
    ],
    [
      "capability.improvement.inspect",
      lazyHandler(() => import("./capabilities/goal_capability_organization.ts"), ({inspectImprovementPolicy}) => (params) => inspectImprovementPolicy(params.policy)),
    ],
    [
      "capability.improvement.configuration",
      lazyHandler(() => import("./capabilities/goal_capability_organization.ts"), ({planImprovementConfiguration}) => (params) => planImprovementConfiguration(params)),
    ],
    [
      "capability_hook.interaction_projection.validate_registration",
      lazyHandler(() => import("./capability_hooks.ts"), ({validateInteractionProjectionHookRegistration}) => (params) => validateInteractionProjectionHookRegistration(
        params.registration,
      )),
    ],
    [
      "capability_hook.interaction_projection.validate",
      lazyHandler(() => import("./capability_hooks.ts"), ({validateInteractionProjectionHookInvocation}) => (params) => validateInteractionProjectionHookInvocation({
        registration: params.registration,
        result: params.result,
      })),
    ],
    [
      "capability_hook.turn_start.validate_registration",
      lazyHandler(() => import("./capability_hooks.ts"), ({validateTurnStartHookRegistration}) => (params) => validateTurnStartHookRegistration(params.registration)),
    ],
    ["capability_hook.turn_context.validate_registration", lazyHandler(() => import("./turn_driver/capability_context.ts"),
      ({validateTurnContextRegistration}) => (params) => validateTurnContextRegistration(params.registration))],
    ["capability_hook.turn_context.validate", lazyHandler(() => import("./turn_driver/capability_context.ts"),
      ({validateTurnContextContribution}) => validateTurnContextContribution)],
    ["capability_hook.turn_context.project", lazyHandler(() => import("./turn_driver/capability_context.ts"),
      ({projectTurnContext}) => projectTurnContext)],
    [
      "capability_hook.turn_start.validate",
      lazyHandler(() => import("./capability_hooks.ts"), ({validateTurnStartHookInvocation}) => (params) => validateTurnStartHookInvocation({
        registration: params.registration,
        result: params.result,
      })),
    ],
    [
      "capability_hook.post_writeback.transaction",
      lazyHandler(() => import("./post_writeback_hook_transaction.ts"), ({evaluatePostWritebackHookTransaction}) => evaluatePostWritebackHookTransaction),
    ],
    ["collaboration.delegation.binding", lazyHandler(() => import("./collaboration/delegation.ts"), ({selectDelegationBinding}) => selectDelegationBinding)],
    ["collaboration.delegation.source_replay", lazyHandler(() => import("./collaboration/delegation.ts"), ({verifyDelegationSourceReplay}) => verifyDelegationSourceReplay)],
    ["collaboration.delegation.request_decision", lazyHandler(() => import("./collaboration/delegation.ts"), ({delegationRequestDecision}) => delegationRequestDecision)],
    ["collaboration.delegation.request_subject", lazyHandler(() => import("./collaboration/delegation.ts"), ({delegationRequestSubject}) => params => delegationRequestSubject(requiredObject(params.entry, "request entry"), requiredObject(params.binding, "binding"), params.expected))],
    ["collaboration.delegation.turn_context", lazyHandler(() => import("./collaboration/delegation.ts"), ({delegationTurnWorkContext}) => delegationTurnWorkContext)],
    ["turn.selection.rejection", lazyHandler(() => import("./turn_driver/selection_rejection.ts"), ({projectTurnSelectionRejection}) => projectTurnSelectionRejection)],
    ["collaboration.delegation.preflight", lazyHandler(() => import("./collaboration/delegation.ts"), ({delegationPreflight}) => delegationPreflight)],
    ["collaboration.delegation.lane_readiness", lazyHandler(() => import("./collaboration/delegation.ts"), ({delegationLaneReadiness}) => delegationLaneReadiness)],
    ["collaboration.delegation.validation_plan", lazyHandler(() => import("./collaboration/delegation.ts"), ({delegationValidationPlan}) => delegationValidationPlan)],
    ["collaboration.delegation.validation_failure", lazyHandler(() => import("./collaboration/delegation.ts"), ({delegationValidationFailure}) => delegationValidationFailure)],
    ["collaboration.delegation.checked_artifacts", lazyHandler(() => import("./collaboration/delegation.ts"), ({delegationCheckedArtifacts}) => delegationCheckedArtifacts)],
    ["collaboration.delegation.inventory_query", lazyHandler(() => import("./collaboration/delegation.ts"), ({delegationInventoryQuery}) => delegationInventoryQuery)],
    ["collaboration.delegation.inventory_page", lazyHandler(() => import("./collaboration/delegation.ts"), ({delegationInventoryPage}) => delegationInventoryPage)],
    ["collaboration.chat_mode", lazyHandler(() => import("./collaboration/chat_mode.ts"), ({planChatMode}) => planChatMode)],
    ["collaboration.goal_draft", lazyHandler(() => import("./collaboration/goal_draft.ts"), ({admitGoalDraft}) => (params) => ({draft: admitGoalDraft(params)}))],
    ["collaboration.conversation.trigger", lazyHandler(() => import("./collaboration/conversation_trigger.ts"), ({resolveConversationTrigger}) => resolveConversationTrigger)],
    ["collaboration.conversation.bot_loop_guard", lazyHandler(() => import("./collaboration/conversation_trigger.ts"), ({evaluateConversationBotLoopGuard}) => evaluateConversationBotLoopGuard)],
    ["collaboration.conversation.scope", lazyHandler(() => import("./collaboration/conversation_scope.ts"), ({resolveConversationScope}) => resolveConversationScope)],
    ["collaboration.project.context", lazyHandler(() => import("./collaboration/project_conversation.ts"), ({resolveProjectConversation}) => resolveProjectConversation)],
    ["status.agent_lane_projection.compact", lazyHandler(() => import("./status/agent_lane_projection_policy.ts"), ({compactAgentLaneStatusPayload}) => compactAgentLaneStatusPayload)],
    ["status.agent_lane_projection.members", lazyHandler(() => import("./status/agent_lane_projection_policy.ts"), ({projectAgentLaneMembers}) => projectAgentLaneMembers)],
    ["collaboration.project.recipient", lazyHandler(() => import("./collaboration/project_conversation.ts"), ({resolveOriginalConversationRecipient}) => resolveOriginalConversationRecipient)],
    ["collaboration.project.response_schema", lazyHandler(() => import("./collaboration/project_conversation.ts"), ({originalConversationResponseSchema}) => originalConversationResponseSchema)],
    ["collaboration.project.return_route", lazyHandler(() => import("./collaboration/semantic_request.ts"), ({verifyOriginalConversationReturnRoute}) => verifyOriginalConversationReturnRoute)],
    ["collaboration.project.request", lazyHandler(() => import("./collaboration/project_conversation.ts"), ({planOriginalConversationRequest}) => planOriginalConversationRequest)],
    ["collaboration.project.continuation", lazyHandler(() => import("./collaboration/project_conversation.ts"), ({planOriginalConversationContinuation}) => planOriginalConversationContinuation)],
    ["collaboration.source.original_conversation_grant", lazyHandler(() => import("./collaboration/source_grants.ts"), ({configureOriginalConversationGrant}) => configureOriginalConversationGrant)],
    ["collaboration.source.original_conversation_access", lazyHandler(() => import("./collaboration/source_grants.ts"), ({requireOriginalConversationGrant}) => requireOriginalConversationGrant)],
    ["collaboration.source.original_conversation_grants", lazyHandler(() => import("./collaboration/source_grants.ts"), ({inspectOriginalConversationGrants}) => inspectOriginalConversationGrants)],
    ["collaboration.project.session_identity", lazyHandler(() => import("./collaboration/conversation_scope.ts"), ({projectConversationIdentity}) => projectConversationIdentity)],
    ["collaboration.steward.session_identity", lazyHandler(() => import("./collaboration/conversation_scope.ts"), ({stewardConversationIdentity}) => stewardConversationIdentity)],
    ["collaboration.steward.memory_policy", lazyHandler(() => import("./collaboration/steward_memory.ts"), ({planStewardMemoryTurn}) => planStewardMemoryTurn)],
    ["collaboration.steward.memory_followup_policy", lazyHandler(() => import("./collaboration/steward_memory.ts"), ({planStewardFollowupOwnerPreferences}) => planStewardFollowupOwnerPreferences)],
    ["collaboration.steward.memory_preferences", lazyHandler(() => import("./collaboration/steward_memory.ts"), ({normalizeStewardMemoryPreferences}) => (params) => ({preferences: normalizeStewardMemoryPreferences(params?.memory_preferences)}))],
    ["collaboration.steward.command", lazyHandler(() => import("./collaboration/conversation_binding.ts"), ({stewardCommand}) => stewardCommand)],
    ["collaboration.steward.authorize_creation", lazyHandler(() => import("./collaboration/conversation_binding.ts"), ({authorizeStewardCreation}) => authorizeStewardCreation)],
    ["collaboration.steward.managed_mode.plan", lazyHandler(() => import("./collaboration/steward_managed_mode.ts"), ({planStewardManagedMode}) => planStewardManagedMode)],
    ["collaboration.steward.managed_mode.executor", lazyHandler(() => import("./collaboration/steward_managed_mode.ts"), ({observeStewardNativeExecutor}) => observeStewardNativeExecutor)],
    ["collaboration.steward.managed_turn.admit", lazyHandler(() => import("./collaboration/steward_managed_mode.ts"), ({admitStewardManagedTurn}) => admitStewardManagedTurn)],
    ["collaboration.session.managed_turn.admit", lazyHandler(() => import("./collaboration/managed_session_admission.ts"), ({admitManagedSessionTurn}) => admitManagedSessionTurn)],
    ["collaboration.session.managed_turn.sandbox_policy", lazyHandler(() => import("./collaboration/managed_session_admission.ts"), ({canonicalNativeTaskSandboxPolicy}) => canonicalNativeTaskSandboxPolicy)],
    ["collaboration.session.managed_identity", lazyHandler(() => import("./collaboration/managed_session_admission.ts"), ({admitManagedSessionIdentity}) => admitManagedSessionIdentity)],
    ["collaboration.steward.monitor.plan", lazyHandler(() => import("./collaboration/steward_managed_mode.ts"), ({planStewardMonitor}) => planStewardMonitor)],
    ["collaboration.steward.monitor.presets.project", lazyHandler(() => import("./collaboration/steward_monitor_presets.ts"), ({projectStewardMonitorPresets}) => projectStewardMonitorPresets)],
    ["collaboration.steward.report.plan", lazyHandler(() => import("./collaboration/steward_reports.ts"), ({planStewardReport}) => planStewardReport)],
    ["collaboration.steward.monitor.observation", lazyHandler(() => import("./collaboration/steward_managed_mode.ts"), ({observeStewardPortfolio}) => observeStewardPortfolio)],
    ["collaboration.steward.monitor.signal_observation", lazyHandler(() => import("./collaboration/steward_signal_monitor.ts"), ({observeStewardSignalMonitor}) => observeStewardSignalMonitor)],
    ["collaboration.steward.monitor.signal_scope.normalize", lazyHandler(() => import("./collaboration/steward_signal_monitor.ts"), ({normalizeStewardSignalMonitorScope}) => (params) => ({signal_scope: normalizeStewardSignalMonitorScope(params?.signal_scope)}))],
    ["collaboration.session.monitor.observation", lazyHandler(() => import("./collaboration/managed_session_admission.ts"), ({observeManagedWork}) => observeManagedWork)],
    ["collaboration.conversation.binding", lazyHandler(() => import("./collaboration/conversation_binding.ts"), ({planConversationBinding}) => planConversationBinding)],
    ["collaboration.conversation.bound_context", lazyHandler(() => import("./collaboration/conversation_binding.ts"), ({resolveBoundConversation}) => resolveBoundConversation)],
    ["collaboration.conversation.local_sessions", lazyHandler(() => import("./collaboration/conversation_binding.ts"), ({listLocalBoundSessions}) => listLocalBoundSessions)],
    ["collaboration.conversation.request", lazyHandler(() => import("./collaboration/conversation_binding.ts"), ({planBoundConversationRequest}) => planBoundConversationRequest)],
    ["collaboration.conversation.agent_target", lazyHandler(() => import("./collaboration/conversation_binding.ts"), ({resolveConversationAgentTarget}) => resolveConversationAgentTarget)],
    ["collaboration.conversation.external_request_lifecycle", lazyHandler(() => import("./collaboration/external_request_lifecycle.ts"), ({evaluateExternalRequestLifecycle}) => evaluateExternalRequestLifecycle)],
    ["collaboration.peer.context_access", lazyHandler(() => import("./collaboration/peer_context.ts"), ({requirePeerContextAccess}) => requirePeerContextAccess)],
    ["collaboration.source.context_authority", lazyHandler(() => import("./collaboration/source_grants.ts"), ({resolveSourceContextAuthority}) => resolveSourceContextAuthority)],
    ["collaboration.source.ingress", lazyHandler(() => import("./collaboration/source_grants.ts"), ({validateSourceIngress}) => validateSourceIngress)],
    ["collaboration.source.execution_bindings", lazyHandler(() => import("./collaboration/source_grants.ts"), ({sourceExecutionBindings}) => sourceExecutionBindings)],
    ["collaboration.source.configure_recipient", lazyHandler(() => import("./collaboration/source_grants.ts"), ({configureSourceRecipient}) => configureSourceRecipient)],
    ["collaboration.source.configure_scope", lazyHandler(() => import("./collaboration/source_grants.ts"), ({configureSourceScope}) => configureSourceScope)],
    ["collaboration.source.revoke_conversation", lazyHandler(() => import("./collaboration/source_grants.ts"), ({revokeConversationSources}) => revokeConversationSources)],
    ["collaboration.source.evidence_goals", lazyHandler(() => import("./collaboration/source_grants.ts"), ({resolveSourceEvidenceGoals}) => resolveSourceEvidenceGoals)],
    ["collaboration.source.configure_evidence_scope", lazyHandler(() => import("./collaboration/source_grants.ts"), ({configureSourceEvidenceScope}) => configureSourceEvidenceScope)],
    ["collaboration.conversation.reply_context", lazyHandler(() => import("./collaboration/conversation_reply_context.ts"), ({projectConversationReplyContext}) => projectConversationReplyContext)],
    ["chat.turn.accept", lazyHandler(() => import("./turn_driver/chat_turn_acceptance.ts"), ({planChatTurnAcceptance}) => planChatTurnAcceptance)],
    ["chat.history.order_legacy_queued", lazyHandler(() => import("../capabilities/manager_context/chat_history_projection.ts"), ({orderLegacyQueuedMessages}) => orderLegacyQueuedMessages)],
    ["chat.history.pending_queued_user", lazyHandler(() => import("../capabilities/manager_context/chat_history_projection.ts"), ({projectPendingQueuedUserMessage}) => projectPendingQueuedUserMessage)],
    ["chat.queue.select", lazyHandler(() => import("./turn_driver/chat_queue_steering.ts"), ({selectQueuedChatTurns}) => selectQueuedChatTurns)],
    ["chat.queue.steer_transcript", lazyHandler(() => import("./turn_driver/chat_queue_steering.ts"), ({planQueuedChatSteerTranscript}) => planQueuedChatSteerTranscript)],
    ["chat.queue.mention", lazyHandler(() => import("./turn_driver/chat_queue_steering.ts"), ({planNativeMentionIngress}) => planNativeMentionIngress)],
    ["chat.queue.steering_readback", lazyHandler(() => import("./turn_driver/chat_queue_steering.ts"), ({planChatSteeringReadback}) => planChatSteeringReadback)],
    ["chat.queue.steer", lazyHandler(() => import("./turn_driver/chat_queue_steering.ts"), ({planQueuedChatSteering}) => planQueuedChatSteering)],
    ["chat.queue.mutate", lazyHandler(() => import("./turn_driver/chat_queue_steering.ts"), ({planQueuedChatMutation}) => planQueuedChatMutation)],
    ["chat.turn.execution_allowed", lazyHandler(() => import("./turn_driver/chat_turn_acceptance.ts"), ({mayContinueChatTurn}) => mayContinueChatTurn)],
    ["chat.turn.recovery_allowed", lazyHandler(() => import("./turn_driver/chat_turn_acceptance.ts"), ({mayRecoverChatTurn}) => mayRecoverChatTurn)],
    ["chat.proposal.project_freshness", lazyHandler(() => import("./collaboration/chat_proposal_freshness.ts"), ({projectProposalFreshness}) => projectProposalFreshness)],
    ["chat.action.normalize", lazyHandler(() => import("./collaboration/chat_action_normalization.ts"), ({normalizeChatAction}) => normalizeChatAction)],
    ["chat.store.transact", lazyHandler(() => import("./chat/chat_store_handler.ts"), ({transactChatStore}) => transactChatStore)],
    ["chat.turn.git_baseline", lazyHandler(() => import("./turn_driver/git_turn_snapshot.ts"), ({captureGitTurnBaseline}) => captureGitTurnBaseline)],
    ["chat.turn.git_changes", lazyHandler(() => import("./turn_driver/git_turn_snapshot.ts"), ({computeGitTurnChanges}) => computeGitTurnChanges)],
    ["collaboration.delegation.observe", lazyHandler(() => import("./collaboration/delegation.ts"), ({transitionDelegationObservation}) => transitionDelegationObservation)],
    ["collaboration.delegation.observe_wake", lazyHandler(() => import("./collaboration/delegation.ts"), ({decideDelegationWakeObservation}) => decideDelegationWakeObservation)],
    ["collaboration.delegation.recover_validated_settlement", lazyHandler(() => import("./collaboration/delegation.ts"), ({recoverValidatedDelegationSettlement}) => recoverValidatedDelegationSettlement)],
    ["collaboration.delegation.stop", lazyHandler(() => import("./collaboration/delegation.ts"), ({decideDelegationStop}) => decideDelegationStop)],
    ["turn.task_validation_failure", lazyHandler(() => import("./turn_driver/task_validation_failure.ts"), ({taskValidationFailure}) => taskValidationFailure)],
    ["collaboration.delegation.revalidated", lazyHandler(() => import("./collaboration/delegation.ts"), ({recoverRevalidatedDelegation}) => recoverRevalidatedDelegation)],
    ["collaboration.delegation.result_use_limits", lazyHandler(() => import("./collaboration/delegation_result_use.ts"), ({delegationResultUseLimits}) => delegationResultUseLimits)],
    ["collaboration.delegation.result_use", lazyHandler(() => import("./collaboration/delegation_result_use.ts"), ({qualifyDelegationResultUse}) => qualifyDelegationResultUse)],
    ["progress_review.evidence_scope", lazyHandler(() => import("./work_items/progress_review_evidence.ts"), ({progressReviewEvidenceScope}) => progressReviewEvidenceScope)],
    ["progress_review.context.qualify", lazyHandler(() => import("./work_items/progress_review_evidence.ts"), ({qualifyProgressReviewContext}) => qualifyProgressReviewContext)],
    ["progress_review.criterion_basis", lazyHandler(() => import("./work_items/progress_review_evidence.ts"), ({progressReviewCriterionBasis}) => progressReviewCriterionBasis)],
    ["collaboration.delegation.adoption", lazyHandler(() => import("./collaboration/delegation.ts"), ({recordDelegationAdoption}) => recordDelegationAdoption)],
    [
      "collaboration.request.normalize",
      lazyHandler(() => import("./collaboration/semantic_request.ts"), ({normalizeCollaborationRequest}) => (params) => normalizeCollaborationRequest(params.request)),
    ],
    ["collaboration.handoff.normalize", lazyHandler(() => import("./collaboration/semantic_request.ts"), ({normalizeCollaborationHandoff}) => (params) => normalizeCollaborationHandoff(params.handoff))],
    ["collaboration.source_context.normalize", lazyHandler(() => import("./collaboration/semantic_request.ts"), ({normalizeCollaborationSourceContext}) => normalizeCollaborationSourceContext)],
    ["collaboration.delegation.dag_guard", lazyHandler(() => import("./collaboration/semantic_request.ts"), ({evaluateDelegationDagGuard}) => evaluateDelegationDagGuard)],
    ["collaboration.request.plan_publication", lazyHandler(() => import("./collaboration/request_control.ts"), ({planControlledRequestPublication}) => planControlledRequestPublication)],
    ["collaboration.request.control", lazyHandler(() => import("./collaboration/request_control.ts"), ({planRequestControl}) => planRequestControl)],
    ["collaboration.request.assess", lazyHandler(() => import("./collaboration/request_control.ts"), ({recordControlledRequestAssessment}) => recordControlledRequestAssessment)],
    ["collaboration.request.amendment_readback", lazyHandler(() => import("./collaboration/request_control.ts"), ({requestAmendmentReadback}) => requestAmendmentReadback)],
    ["goal.amendment.request_receipt", lazyHandler(() => import("./goals/goal_amendment_authority.ts"), ({projectRequestAmendmentReceipt}) => projectRequestAmendmentReceipt)],
    ["goal.vision_packet.compact", lazyHandler(() => import("./goals/goal_vision_packet_policy.ts"), ({evaluateGoalVisionPacketCompact}) => evaluateGoalVisionPacketCompact)],
    ["collaboration.inbox.attention", lazyHandler(() => import("./collaboration/inbox_attention.ts"), ({planInboxAttention}) => planInboxAttention)],
    ["collaboration.inbox.read", lazyHandler(() => import("./collaboration/inbox_read.ts"), ({readCollaborationInbox}) => readCollaborationInbox)],
    ["multi_subagent.native_result_inbox", lazyHandler(() => import("./capabilities/native_child_result_inbox.ts"), ({nativeChildResultInbox}) => nativeChildResultInbox)],
    ["collaboration.result.plan_receiver_actions", lazyHandler(() => import("./collaboration/result_publication.ts"), ({planReceiverActions}) => planReceiverActions)],
    ["collaboration.result.plan_publication", lazyHandler(() => import("./collaboration/result_publication.ts"), ({planCollaborationResult}) => planCollaborationResult)],
    ["collaboration.result.task_checked_outputs", lazyHandler(() => import("./collaboration/checked_output.ts"), ({taskCheckedOutputs}) => taskCheckedOutputs)],
    ["collaboration.result.attachment_refs", lazyHandler(() => import("./collaboration/result_publication.ts"), ({resultAttachmentRefs}) => resultAttachmentRefs)],
    ["collaboration.result.delivery_ready", lazyHandler(() => import("./collaboration/result_publication.ts"), ({collaborationResultDeliveryReady}) => collaborationResultDeliveryReady)],
    ["collaboration.peer_host_route.select", lazyHandler(() => import("./collaboration/peer_route_selection.ts"), ({selectObservedPeerHostRoute}) => selectObservedPeerHostRoute)],
    ["collaboration.peer_host_route.managed_sessions", lazyHandler(() => import("./collaboration/peer_route_selection.ts"), ({evaluateManagedRuntimePeerSessions}) => evaluateManagedRuntimePeerSessions)],
    ["collaboration.session_fabric.project_ssh_host_catalog", lazyHandler(() => import("./collaboration/session_quota_fabric.ts"), ({projectSshHostCatalogRequest}) => projectSshHostCatalogRequest)],
    ["collaboration.session_fabric.evaluate_governed_session_handover", lazyHandler(() => import("./collaboration/session_quota_fabric.ts"), ({evaluateGovernedSessionHandover}) => evaluateGovernedSessionHandover)],
    ["runtime.background.project", lazyHandler(() => import("./runtime/background_services.ts"), ({projectBackgroundServices}) => projectBackgroundServices)],
    ["runtime.execution_identity.codex", lazyHandler(() => import("./runtime/execution_identity.ts"), ({readCodexExecutionIdentity}) => readCodexExecutionIdentity)],
    ["runtime.execution_identity.match", lazyHandler(() => import("./runtime/execution_identity.ts"), ({matchExecutionDeclaration}) => matchExecutionDeclaration)],
    ["runtime.run_compaction.project", lazyHandler(() => import("./runtime/run_compaction_policy.ts"), ({evaluateRunCompactionPolicy}) => evaluateRunCompactionPolicy)],
    ["runtime.codex_heartbeat_interrupt.observe", lazyHandler(() => import("./runtime/codex_turn_interrupt.ts"), ({readCodexHeartbeatInterruptObservation}) => readCodexHeartbeatInterruptObservation)],
    [
      "collaboration.goal_instance.decide",
      lazyHandler(() => import("./collaboration/goal_instance_lifecycle.ts"), ({decideCollaborationLifecycle}) => (params) => decideCollaborationLifecycle(params)),
    ],
    ["collaboration.goal_instance.inspect_original_requests", lazyHandler(() => import("./collaboration/goal_instance_lifecycle.ts"), ({inspectOriginalRequestBatch}) => inspectOriginalRequestBatch)],
    ["external_evidence.discover", lazyHandler(() => import("./capabilities/external_evidence.ts"), ({projectExternalEvidenceDiscovery}) => projectExternalEvidenceDiscovery)],
    ["external_evidence.plan", lazyHandler(() => import("./capabilities/external_evidence.ts"), ({planExternalEvidenceRequest}) => planExternalEvidenceRequest)],
    ["external_evidence.receipt", lazyHandler(() => import("./capabilities/external_evidence.ts"), ({recordExternalEvidenceReceiptObservation}) => recordExternalEvidenceReceiptObservation)],
    ["external_evidence.admit", lazyHandler(() => import("./capabilities/external_evidence.ts"), ({evaluateExternalEvidenceAdmission}) => evaluateExternalEvidenceAdmission)],
    ["external_evidence.retire", lazyHandler(() => import("./capabilities/external_evidence.ts"), ({projectExternalEvidenceRetirement}) => projectExternalEvidenceRetirement)],
    ["performance_diagnosis.plan", lazyHandler(() => import("./capabilities/performance_diagnosis.ts"), ({planPerformanceDiagnosis}) => planPerformanceDiagnosis)],
    ["performance_diagnosis.inspect", lazyHandler(() => import("./capabilities/performance_diagnosis.ts"), ({summarizePerformanceProfile}) => summarizePerformanceProfile)],
    ["content_reference.search", lazyHandler(() => import("./capabilities/content_reference.ts"), ({searchContentReferences}) => searchContentReferences)],
    ["content_reference.capture", lazyHandler(() => import("./capabilities/content_reference.ts"), ({captureContentReference}) => captureContentReference)],
    ["content_reference.draft", lazyHandler(() => import("./capabilities/content_reference.ts"), ({planReferenceDraft}) => planReferenceDraft)],
    ["content_media.plan", lazyHandler(() => import("./capabilities/content_media.ts"), ({validateMediaPlan}) => validateMediaPlan)],
    ["content_media.transition", lazyHandler(() => import("./capabilities/content_media.ts"), ({transitionMediaRender}) => transitionMediaRender)],
    ["content_media.result", lazyHandler(() => import("./capabilities/content_media.ts"), ({validateMediaResult}) => validateMediaResult)],
    ["content_media.image_plan", lazyHandler(() => import("./capabilities/content_media_image.ts"), ({validateImagePlan}) => validateImagePlan)],
    ["content_media.image_transition", lazyHandler(() => import("./capabilities/content_media_image.ts"), ({transitionImage}) => transitionImage)],
    ["content_media.generation_plan", lazyHandler(() => import("./capabilities/content_media_generation.ts"), ({validateGenerationPlan}) => validateGenerationPlan)],
    ["content_media.generation_transition", lazyHandler(() => import("./capabilities/content_media_generation.ts"), ({transitionGeneration}) => transitionGeneration)],
    ["reward_memory.decision.plan", lazyHandler(() => import("./capabilities/reward_memory_decision.ts"), ({planRewardMemoryDecision}) => planRewardMemoryDecision)],
    ["reward_memory.decision.project", lazyHandler(() => import("./capabilities/reward_memory_decision.ts"), ({projectRewardMemoryDecision}) => projectRewardMemoryDecision)],
    ["reward_memory.read_authority.surface_checkpoints", lazyHandler(() => import("./capabilities/reward_memory_decision.ts"), ({buildRewardMemorySurfaceReadCheckpoints}) => buildRewardMemorySurfaceReadCheckpoints)],
    ["reward_memory.binding.select", lazyHandler(() => import("./capabilities/reward_memory_binding.ts"), ({selectRewardMemoryBinding}) => selectRewardMemoryBinding)],
    ["reward_memory.binding.plan", lazyHandler(() => import("./capabilities/reward_memory_binding.ts"), ({planRewardMemoryBinding}) => planRewardMemoryBinding)],
    ["reward_memory.binding.patch", lazyHandler(() => import("./capabilities/reward_memory_binding.ts"), ({patchRewardMemoryBinding}) => patchRewardMemoryBinding)],
    ["reward_memory.binding.verify_readback", lazyHandler(() => import("./capabilities/reward_memory_binding.ts"), ({verifyRewardMemoryBindingReadback}) => verifyRewardMemoryBindingReadback)],
    ["reward_memory.binding.project", lazyHandler(() => import("./capabilities/reward_memory_binding.ts"), ({projectRewardMemoryBindings}) => projectRewardMemoryBindings)],
    ["reward_memory.app_outcome.bind", lazyHandler(() => import("./capabilities/reward_memory_app_outcome.ts"), ({bindRewardMemoryAppOutcome}) => bindRewardMemoryAppOutcome)],
    ["reward_memory.app_outcome.identity", lazyHandler(() => import("./capabilities/reward_memory_app_outcome.ts"), ({rewardMemoryAppOutcomeIdentity}) => rewardMemoryAppOutcomeIdentity)],
    ["manager.return_delivery.enroll", lazyHandler(() => import("./collaboration/return_recovery.ts"), ({enrollReturnWitness}) => enrollReturnWitness)],
    [
      "manager.return_delivery.transact",
      lazyHandler(() => import("./collaboration/return_delivery.ts"), ({transactManagerReturnDelivery}) => transactManagerReturnDelivery),
    ],
    [
      "manager.return_delivery.classify_verification",
      lazyHandler(() => import("./collaboration/return_delivery.ts"), ({classifyManagerReturnVerification}) => (params) => classifyManagerReturnVerification(params.outcome)),
    ],
    [
      "settlement.identity",
      (params) => settlementIdentity(settlementIdentityInput(params)),
    ],
    [
      "settlement.identity_full",
      (params) => {
        const identity = settlementIdentity(
          settlementIdentityInput(params),
        );
        return { identity, payload: settlementIdentityPayload(identity) };
      },
    ],
    [
      "settlement.effect_ids_match",
      (params) => effectIdsMatch(
        typeof params.committed_effect_id === "string"
          ? params.committed_effect_id
          : null,
        requiredString(params.expected_effect_id, "expected_effect_id"),
      ),
    ],
    [
      "settlement.open_todo_semantic_checkpoint",
      lazyHandler(() => import("./goals/vision_checkpoint.ts"), ({qualifiesOpenTodoSemanticCheckpoint}) => (params) =>
        qualifiesOpenTodoSemanticCheckpoint(params.writeback, settlementIdentity(settlementIdentityInput(params.identity)))),
    ],
    [
      "settlement.receipt_bound_monitor_phase",
      lazyHandler(() => import("./quota/settlement_phase.ts"), ({receiptBoundMonitorPhase}) => (params) => receiptBoundMonitorPhase({
        poll_present: params.poll_present === true,
        material_change: params.material_change === true,
        durable_writeback_present: params.durable_writeback_present === true,
        quota_spend_present: params.quota_spend_present === true,
      })),
    ],
    [
      "settlement.receipt_bound_replay_phase",
      lazyHandler(() => import("./quota/settlement_phase.ts"), ({receiptBoundReplayPhase}) => (params) => receiptBoundReplayPhase({
        binding_kind: params.binding_kind === undefined
          ? undefined
          : requireStringLiteral(
            params.binding_kind,
            SETTLEMENT_BINDING_KINDS,
            "binding_kind",
            "binding_kind has an unsupported settlement binding kind",
          ),
        writeback_completes_binding:
          params.writeback_completes_binding === true,
        completion_receipt_present: params.completion_receipt_present === true,
        durable_writeback_present: params.durable_writeback_present === true,
        quota_spend_present: params.quota_spend_present === true,
      })),
    ],
    [
      "settlement.receipt",
      (params) => settlementReceipt(
        settlementIdentityInput(params.identity),
        settlementStepKind(params.step_kind, "step_kind"),
        typeof params.source_ref === "string" ? params.source_ref : undefined,
      ),
    ],
    [
      "settlement.bind_gate",
      (params) => settlementBindGate(settlementResultInput(params.result, "result")),
    ],
    [
      "settlement.bind_reduce",
      (params) => settlementBindReduce(
        settlementResultInput(params.current, "current"),
        settlementResultInput(params.next, "next"),
      ),
    ],
    [
      "settlement.plan_payload",
      (params) => settlementPlanPayload(settlementPlanInput(params.plan, "plan")),
    ],
    ["settlement.turn_scoped_cli_plan", lazyHandler(() => import("./quota/settlement_plan.ts"),
      ({turnScopedCliSettlementPlanPayload}) => turnScopedCliSettlementPlanPayload)],
    ["work_item.external_progress_review.evaluate", lazyHandler(() => import("./work_items/external_progress_review_policy.ts"),
      ({evaluateExternalProgressReview}) => evaluateExternalProgressReview)],
    [
      "settlement.result_payload",
      (params) => settlementResultPayload(
        settlementResultInput(params.result, "result"),
      ),
    ],

    ["turn.settlement.reduce", lazyHandler(() => import("./turn_driver/settlement.ts"), ({reduceTurnSettlementTransaction}) => reduceTurnSettlementTransaction)],
    ["turn.host_todo_completion.evaluate", lazyHandler(() => import("./turn_driver/host_todo_completion.ts"), ({evaluateHostTodoCompletion}) => evaluateHostTodoCompletion)],
    ["work_item.interaction_execution.project", lazyHandler(() => import("./work_items/interaction_contract.ts"), ({projectInteractionExecution}) => projectInteractionExecution)],
    ["work_item.interaction_cli_actions.project", lazyHandler(() => import("./work_items/interaction_cli_channel_policy.ts"), ({projectInteractionNextCliActions}) => projectInteractionNextCliActions)],
    ["work_item.interaction_cli_channel.project", lazyHandler(() => import("./work_items/interaction_cli_channel_policy.ts"), ({projectInteractionCliChannel}) => projectInteractionCliChannel)],
    ["work_item.execution_preparation.project", lazyHandler(() => import("./work_items/execution_preparation.ts"), ({projectExecutionPreparation}) => projectExecutionPreparation)],
    ["work_item.interaction_reads.project", lazyHandler(() => import("./quota/turn_envelope.ts"), ({projectInteractionReadsAndGuidance}) => projectInteractionReadsAndGuidance)],
    ["work_item.blocked_wait_observation.project", lazyHandler(() => import("./work_items/interaction_contract.ts"), ({projectBlockedSuccessorWaitObservation}) => projectBlockedSuccessorWaitObservation)],
    ["work_item.context.plan", lazyHandler(() => import("./work_items/interaction_contract.ts"), ({planInteractionWorkContext}) => planInteractionWorkContext)],
    ["work_item.context.project", lazyHandler(() => import("./work_items/interaction_contract.ts"), ({readAndProjectInteractionWorkContext}) => readAndProjectInteractionWorkContext)],
    ["work_item.replan_settlement.project", lazyHandler(() => import("./work_items/replan_settlement.ts"), ({projectReplanSettlementContract}) => projectReplanSettlementContract)],
    ["work_item.replan_semantics.project", lazyHandler(() => import("./work_items/replan_semantics.ts"), ({projectReplanWriteback}) => projectReplanWriteback)],
    ["work_item.replan_context.project", lazyHandler(() => import("./work_items/replan_context.ts"), ({readAndProjectReplanContext}) => readAndProjectReplanContext)],
    ["work_item.replan_context.project_snapshot", lazyHandler(() => import("./work_items/replan_context.ts"), ({projectReplanContextSnapshot}) => projectReplanContextSnapshot)],
    ["work_item.yardstick.capture", lazyHandler(() => import("./work_items/yardstick_decision.ts"), ({normalizeWorkYardstickCapture}) => normalizeWorkYardstickCapture)],
    ["work_item.yardstick.presentation", lazyHandler(() => import("./work_items/yardstick_source.ts"), ({projectWorkYardstickPresentations}) => projectWorkYardstickPresentations)],
    ["work_item.yardstick.sources", lazyHandler(() => import("./work_items/yardstick_source.ts"), ({projectWorkYardstickSourceRequests}) => projectWorkYardstickSourceRequests)],
    ["work_item.yardstick.continuation", lazyHandler(() => import("./work_items/yardstick_source.ts"), ({validateWorkYardstickContinuation}) => validateWorkYardstickContinuation)],
    ["work_item.lifecycle.evaluate", lazyHandler(() => import("./work_items/lifecycle_policy.ts"), ({evaluateWorkItemLifecyclePolicy}) => evaluateWorkItemLifecyclePolicy)],
    ["explore.finding.admit", lazyHandler(() => import("./capabilities/explore_work_finding.ts"), ({admitExploreWorkFinding}) => admitExploreWorkFinding)],
    ["explore.finding.receipt", lazyHandler(() => import("./work_items/yardstick_decision.ts"), ({projectExploreFindingReceipt}) => projectExploreFindingReceipt)],
    ["explore.configuration.resolve", lazyHandler(() => import("./capabilities/explore_configuration.ts"), ({resolveExploreConfiguration}) => resolveExploreConfiguration)],
    ["explore.configuration.goal", lazyHandler(() => import("./capabilities/explore_configuration.ts"), ({resolveExploreGoalConfiguration}) => resolveExploreGoalConfiguration)],
    ["explore.configuration.plan", lazyHandler(() => import("./capabilities/explore_configuration.ts"), ({planExploreConfiguration}) => planExploreConfiguration)],
    ["explore.result.normalize", lazyHandler(() => import("./capabilities/explore_result_writeback.ts"), ({normalizeExploreResultAttachment}) => normalizeExploreResultAttachment)],
    ["explore.execution.normalize", lazyHandler(() => import("./capabilities/explore_execution_observation.ts"), ({normalizeExploreExecutionObservation}) => normalizeExploreExecutionObservation)],
    ["explore.measurements.normalize", lazyHandler(() => import("./capabilities/explore_measurements.ts"), ({normalizeExploreMeasurementsRequest}) => normalizeExploreMeasurementsRequest)],
    ["explore.result.evolution", lazyHandler(() => import("./capabilities/explore_result_writeback.ts"), ({planExploreQuestionEvolution}) => planExploreQuestionEvolution)],
    ["explore.result.intent", lazyHandler(() => import("./capabilities/explore_result_writeback.ts"), ({produceExploreResultIntent}) => produceExploreResultIntent)],
    ["explore.turn_context", lazyHandler(() => import("./capabilities/explore_context_delivery.ts"),
      ({projectEmptyExploreTurnContext}) => async params => {
        const empty = projectEmptyExploreTurnContext(params);
        if (empty !== undefined) return empty;
        const {projectExploreTurnContext} = await import("./capabilities/explore_turn_context.ts");
        const yardstick = params.graph_enabled === true && params.yardstick_enabled === true
          ? await import("./work_items/yardstick_decision.ts") : undefined;
        return projectExploreTurnContext(params, yardstick);
      })],
    ["explore.research.normalize", lazyHandler(() => import("./capabilities/explore_research.ts"), ({normalizeResearchObservation}) => normalizeResearchObservation)],
    ["explore.research.validate_attribution", lazyHandler(() => import("./capabilities/explore_research.ts"), ({validateResearchAttribution}) => validateResearchAttribution)],
    ["explore.research.validate_execution", lazyHandler(() => import("./capabilities/explore_research_execution.ts"), ({validateResearchExecution}) => validateResearchExecution)],
    ["explore.research.composition_policy", lazyHandler(() => import("./capabilities/explore_research_execution.ts"), ({normalizeResearchCompositionPolicy}) => normalizeResearchCompositionPolicy)],
    ["explore.research.composition_facts", lazyHandler(() => import("./capabilities/explore_research_execution.ts"), ({researchCompositionFacts}) => researchCompositionFacts)],
    ["explore.research.composition", lazyHandler(() => import("./capabilities/explore_research_execution.ts"), ({projectResearchComposition}) => projectResearchComposition)],
    ["explore.research.composition_writeback", lazyHandler(() => import("./capabilities/explore_research_execution.ts"), ({qualifyResearchCompositionWriteback}) => qualifyResearchCompositionWriteback)],
    ["explore.research.composition_successor", lazyHandler(() => import("./capabilities/explore_research_execution.ts"), ({validateResearchCompositionSuccessor}) => validateResearchCompositionSuccessor)],
    ["explore.research.completion", lazyHandler(() => import("./capabilities/explore_research_execution.ts"), ({qualifyResearchCompletion}) => qualifyResearchCompletion)],
    ["explore.research.frontier", lazyHandler(() => import("./capabilities/explore_research.ts"), ({projectResearchFrontier}) => projectResearchFrontier)],
    ["explore.yardstick_fidelity.evaluate", lazyHandler(() => import("./capabilities/yardstick_fidelity.ts"), ({evaluateScopedYardstickFidelity}) => evaluateScopedYardstickFidelity)],
    ["explore.budgeted_continuation.evaluate", lazyHandler(() => import("./capabilities/budgeted_continuation.ts"), ({evaluateBudgetedContinuationPlan}) => evaluateBudgetedContinuationPlan)],
    ["explore.counterfactual_continuation.evaluate", lazyHandler(() => import("./capabilities/counterfactual_continuation.ts"), ({evaluateCounterfactualContinuations}) => evaluateCounterfactualContinuations)],
    ["explore.evolutionary_population.evaluate", lazyHandler(() => import("./capabilities/evolutionary_search.ts"), ({evaluateEvolutionaryPopulation}) => evaluateEvolutionaryPopulation)],
    ["explore.trajectory_plateau.evaluate", lazyHandler(() => import("./capabilities/trajectory_plateau.ts"), ({evaluateTrajectoryPlateau}) => evaluateTrajectoryPlateau)],
    ["explore.checkpoint_ratchet.evaluate", lazyHandler(() => import("./capabilities/checkpoint_ratchet.ts"), ({evaluateCheckpointRatchetDecision}) => evaluateCheckpointRatchetDecision)],
    ["turn_driver.execution_config.resolve", lazyHandler(() => import("./turn_driver/turn_execution_config.ts"), ({resolveTurnExecutionConfig}) => resolveTurnExecutionConfig)],
    ["turn_driver.research_mode.project_context", lazyHandler(() => import("./turn_driver/turn_execution_config.ts"), ({projectResearchModeContextSlot}) => projectResearchModeContextSlot)],
    ["methodology.operators.catalog", lazyHandler(() => import("./capabilities/stage_methodology_operator.ts"), ({listStageMethodologyOperators}) => listStageMethodologyOperators)],
    ["methodology.operator.verify_output", lazyHandler(() => import("./capabilities/stage_methodology_operator.ts"), ({verifyMethodologyOperatorOutputHandler}) => verifyMethodologyOperatorOutputHandler)],
  ["work_item.replan_history.project", lazyHandler(() => import("./work_items/replan_history_settlement.ts"), ({projectSettledReplanHistory}) => projectSettledReplanHistory)],
  ["work_item.replan_history.project_snapshot", lazyHandler(() => import("./work_items/replan_history_snapshot.ts"), ({projectReplanHistorySnapshot}) => projectReplanHistorySnapshot)],

    [
      "work_item.replan_settlement.reentry",
      lazyHandler(() => import("./work_items/replan_settlement.ts"), ({projectTodoLifecycleSettlementReentry}) => projectTodoLifecycleSettlementReentry),
    ],
    [
      "work_item.autonomous_replan_policy.evaluate",
      lazyHandler(() => import("./work_items/autonomous_replan_policy_rules.ts"), ({evaluateAutonomousReplanPolicy}) => evaluateAutonomousReplanPolicy),
    ],
    [
      "work_item.progress_observation.evaluate",
      lazyHandler(() => import("./work_items/progress_observation_policy.ts"), ({evaluateProgressObservationPolicy}) => evaluateProgressObservationPolicy),
    ],
    [
      "verify_tree.release",
      lazyHandler(() => import("./verify_tree/release.ts"), ({releaseVerifyTree}) => releaseVerifyTree),
    ],
    [
      "verify_tree.frontier.project",
      lazyHandler(() => import("./verify_tree/frontier.ts"), ({projectVerifyTreeFrontierFromRuntime}) => projectVerifyTreeFrontierFromRuntime),
    ],
    [
      "domain_pack.external_event_ledger.apply",
      lazyHandler(() => import("./domain_pack/external_event_ledger.ts"), ({applyExternalEventLedgerFromRuntime}) => applyExternalEventLedgerFromRuntime),
    ],
    [
      "domain_pack.external_event_ledger.project",
      lazyHandler(() => import("./domain_pack/external_event_ledger.ts"), ({projectExternalEventLedgerFromRuntime}) => projectExternalEventLedgerFromRuntime),
    ],
    [
      "domain_pack.external_event_ledger.verify",
      lazyHandler(() => import("./domain_pack/external_event_ledger.ts"), ({verifyExternalEventLedgerFromRuntime}) => verifyExternalEventLedgerFromRuntime),
    ],
    [
      "domain_pack.manifest.validate",
      lazyHandler(
        () => import("./domain_pack/manifest.ts"),
        ({ validateDomainPackManifest }) => (params) =>
          validateDomainPackManifest(Object.hasOwn(params, "manifest") ? params.manifest : params),
      ),
    ],
    [
      "domain_pack.manifest.qualify",
      lazyHandler(
        () => import("./domain_pack/manifest.ts"),
        ({ qualifyDomainPackExecution }) => (params) =>
          qualifyDomainPackExecution(params as never),
      ),
    ],
    [
      "domain_capability.catalog",
      lazyHandler(
        () => import("./domain_pack/builtin_capabilities.ts"),
        ({ dispatchBuiltinDomainCapabilityMethod }) =>
          (params) => dispatchBuiltinDomainCapabilityMethod("domain_capability.catalog", params),
      ),
    ],
    [
      "domain_capability.propose_transitions",
      lazyHandler(
        () => import("./domain_pack/builtin_capabilities.ts"),
        ({ dispatchBuiltinDomainCapabilityMethod }) =>
          (params) =>
            dispatchBuiltinDomainCapabilityMethod("domain_capability.propose_transitions", params),
      ),
    ],
    [
      "domain_capability.project_frontstage",
      lazyHandler(
        () => import("./domain_pack/builtin_capabilities.ts"),
        ({ dispatchBuiltinDomainCapabilityMethod }) =>
          (params) =>
            dispatchBuiltinDomainCapabilityMethod("domain_capability.project_frontstage", params),
      ),
    ],
    [
      "handoff.fragments.evaluate",
      lazyHandler(() => import("./handoff/handoff_fragments_policy.ts"), ({evaluateHandoffFragments}) => evaluateHandoffFragments),
    ],
    [
      "heartbeat.task_body.evaluate",
      lazyHandler(() => import("./heartbeat/task_body_policy.ts"), ({evaluateHeartbeatTaskBody}) => evaluateHeartbeatTaskBody),
    ],
    [
      "todo.supervise.plan",
      lazyHandler(() => import("./todos/supervise_plan.ts"), ({evaluateTodoSupervisionPlan}) => evaluateTodoSupervisionPlan),
    ],
  ]);
}

export async function dispatchEffectRuntimeMethod(
  handlers: ReadonlyMap<string, EffectRuntimeHandler>,
  method: string,
  params: JsonObject,
): Promise<unknown> {
  const handler = handlers.get(method);
  if (!handler) {
    throw new EffectRuntimeRequestError(
      "unsupported Effect runtime method",
      "unsupported_method",
    );
  }
  return await handler(params);
}
