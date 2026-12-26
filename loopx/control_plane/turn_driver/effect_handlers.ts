import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import {
  lazyHandler,
  type EffectRuntimeHandlerEntry,
} from "../effect_runtime_handler_registry.ts";
import {
  requireJsonObject as requiredObject,
  requireNonEmptyString as requiredString,
} from "../runtime_decode.ts";
import type { TurnJournalInspectionRequest } from "./turn_journal.ts";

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

export function createTurnDriverEffectHandlers(): readonly EffectRuntimeHandlerEntry[] {
  return [
    [
      "turn_journal.inspect",
      lazyHandler(() => import("./turn_journal.ts"), ({interpretTurnJournal}) => (params) => interpretTurnJournal(turnJournalInspectionRequest(params))),
    ],
    ["host_failure.retry", lazyHandler(() => import("./host_failure.ts"), ({hostFailureRetryRequest}) => hostFailureRetryRequest)],
    ["host_failure.record", lazyHandler(() => import("./host_failure.ts"), ({hostFailureRecordRequest}) => hostFailureRecordRequest)],
    ["host_failure.observe", lazyHandler(() => import("./host_failure.ts"), ({hostFailureObservationRequest}) => hostFailureObservationRequest)],
    ["turn.controller", lazyHandler(() => import("./loop_controller.ts"), ({controllerRequest}) => controllerRequest)],
    ["turn.codex_role_context", lazyHandler(() => import("./turn_journal.ts"),
      ({resolveCodexRoleConfiguration}) => (params) => {
        const request = requiredObject(params, "turn.codex_role_context params");
        return resolveCodexRoleConfiguration(request.predecessor, request.requested, request.operator_input);
      })],
    ["turn_journal.write", lazyHandler(() => import("./turn_journal_effects.ts"), ({commitTurnJournal}) => commitTurnJournal)],
    ["turn_journal.confirm", lazyHandler(() => import("./turn_journal_effects.ts"), ({confirmTurnJournal}) => confirmTurnJournal)],
    ["turn_journal.controller_input", lazyHandler(() => import("./controller_input.ts"), ({queueControllerInput}) => queueControllerInput)],
    ["turn_journal.controller_input.advance", lazyHandler(() => import("./controller_input.ts"), ({advanceControllerInput}) => advanceControllerInput)],
    ["turn_journal.controller_input.project", lazyHandler(() => import("./controller_input.ts"), ({projectControllerInput}) => projectControllerInput)],
    ["turn_journal.find_settlement", lazyHandler(() => import("./turn_journal_query.ts"), ({findTurnJournalBySettlement}) => findTurnJournalBySettlement)],
    ["turn_journal.find_instance", lazyHandler(() => import("./turn_journal_query.ts"), ({findTurnJournalByInstance}) => findTurnJournalByInstance)],
    ["turn_journal.find_instances", lazyHandler(() => import("./turn_journal_query.ts"), ({findTurnJournalsByInstance}) => findTurnJournalsByInstance)],
    ["turn_journal.observed_capabilities", lazyHandler(() => import("./turn_journal_query.ts"), ({readTurnJournalCapabilities}) => readTurnJournalCapabilities)],
    ["turn.memory", lazyHandler(() => import("../capabilities/turn_memory.ts"), ({turnMemory}) => turnMemory)],
    ["turn.delivery_route.evaluate", lazyHandler(() => import("./delivery_continuity.ts"), ({evaluateDeliveryRoute}) => evaluateDeliveryRoute)],
    ["turn.measure_ordinary_tokens", lazyHandler(() => import("../measure-adapter.ts"), ({measure}) => measure)],
    ["effect.program_from_ordered_steps", lazyHandler(() => import("./settlement_handlers.ts"), ({handleEffectProgramFromOrderedSteps}) => handleEffectProgramFromOrderedSteps)],
    ["effect.interpret_quota", lazyHandler(() => import("./settlement_handlers.ts"), ({handleEffectInterpretQuota}) => handleEffectInterpretQuota)],
    ["effect.interpret_turn_result", lazyHandler(() => import("./settlement_handlers.ts"), ({handleEffectInterpretTurnResult}) => handleEffectInterpretTurnResult)],
    ["turn.selection.rejection", lazyHandler(() => import("./selection_rejection.ts"), ({projectTurnSelectionRejection}) => projectTurnSelectionRejection)],
    ["turn.task_validation_failure", lazyHandler(() => import("./task_validation_failure.ts"), ({taskValidationFailure}) => taskValidationFailure)],
    ["settlement.identity", lazyHandler(() => import("./settlement_handlers.ts"), ({handleSettlementIdentity}) => handleSettlementIdentity)],
    ["settlement.identity_full", lazyHandler(() => import("./settlement_handlers.ts"), ({handleSettlementIdentityFull}) => handleSettlementIdentityFull)],
    ["settlement.effect_ids_match", lazyHandler(() => import("./settlement_handlers.ts"), ({handleSettlementEffectIdsMatch}) => handleSettlementEffectIdsMatch)],
    ["settlement.open_todo_semantic_checkpoint", lazyHandler(() => import("./settlement_handlers.ts"), ({handleSettlementOpenTodoSemanticCheckpoint}) => handleSettlementOpenTodoSemanticCheckpoint)],
    [
      "settlement.receipt_bound_monitor_phase",
      lazyHandler(() => import("../quota/settlement_phase.ts"), ({receiptBoundMonitorPhase}) => (params) => receiptBoundMonitorPhase({
        poll_present: params.poll_present === true,
        material_change: params.material_change === true,
        durable_writeback_present: params.durable_writeback_present === true,
        quota_spend_present: params.quota_spend_present === true,
      })),
    ],
    ["settlement.receipt_bound_replay_phase", lazyHandler(() => import("./settlement_handlers.ts"), ({handleSettlementReceiptBoundReplayPhase}) => handleSettlementReceiptBoundReplayPhase)],
    ["settlement.receipt", lazyHandler(() => import("./settlement_handlers.ts"), ({handleSettlementReceipt}) => handleSettlementReceipt)],
    ["settlement.bind_gate", lazyHandler(() => import("./settlement_handlers.ts"), ({handleSettlementBindGate}) => handleSettlementBindGate)],
    ["settlement.bind_reduce", lazyHandler(() => import("./settlement_handlers.ts"), ({handleSettlementBindReduce}) => handleSettlementBindReduce)],
    ["settlement.plan_payload", lazyHandler(() => import("./settlement_handlers.ts"), ({handleSettlementPlanPayload}) => handleSettlementPlanPayload)],
    ["settlement.turn_scoped_cli_plan", lazyHandler(() => import("../quota/settlement_plan.ts"), ({turnScopedCliSettlementPlanPayload}) => turnScopedCliSettlementPlanPayload)],
    ["settlement.result_payload", lazyHandler(() => import("./settlement_handlers.ts"), ({handleSettlementResultPayload}) => handleSettlementResultPayload)],
    ["turn.settlement.reduce", lazyHandler(() => import("./settlement.ts"), ({reduceTurnSettlementTransaction}) => reduceTurnSettlementTransaction)],
    ["turn.host_todo_completion.evaluate", lazyHandler(() => import("./host_todo_completion.ts"), ({evaluateHostTodoCompletion}) => evaluateHostTodoCompletion)],
    ["turn_driver.execution_config.resolve", lazyHandler(() => import("./turn_execution_config.ts"), ({resolveTurnExecutionConfig}) => resolveTurnExecutionConfig)],
    ["turn_driver.research_mode.project_context", lazyHandler(() => import("./turn_execution_config.ts"), ({projectResearchModeContextSlot}) => projectResearchModeContextSlot)],
  ];
}
