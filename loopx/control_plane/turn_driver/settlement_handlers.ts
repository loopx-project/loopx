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
} from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { qualifiesOpenTodoSemanticCheckpoint } from "../goals/vision_checkpoint.ts";
import { receiptBoundReplayPhase } from "../quota/settlement_phase.ts";
import {
  optionalNonEmptyString as optionalString,
  requireBoolean,
  requireJsonObject as requiredObject,
  requireNonEmptyString as requiredString,
  requireStringLiteral,
} from "../runtime_decode.ts";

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
    ...(input.request_subject === undefined
      ? {}
      : { request_subject: executionRequestSubject(input.request_subject) }),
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

export function handleEffectProgramFromOrderedSteps(params: JsonObject): unknown {
  return effectProgramFromOrderedSteps(
    Array.isArray(params.ordered_steps) ? params.ordered_steps : [],
    typeof params.execution_mode === "string" ? params.execution_mode : null,
    Object.hasOwn(params, "include_raw")
      ? requireBoolean(params.include_raw, "include_raw")
      : true,
  );
}

export function handleEffectInterpretQuota(params: JsonObject): unknown {
  return interpretQuotaShouldRunPacket(
    asObject(params.packet),
    asObject(params.identity),
  );
}

export function handleEffectInterpretTurnResult(params: JsonObject): unknown {
  return interpretTurnResultPacket(
    asObject(params.packet),
    asObject(params.identity),
  );
}

export function handleSettlementIdentity(params: JsonObject): unknown {
  return settlementIdentity(settlementIdentityInput(params));
}

export function handleSettlementIdentityFull(params: JsonObject): unknown {
  const identity = settlementIdentity(settlementIdentityInput(params));
  return { identity, payload: settlementIdentityPayload(identity) };
}

export function handleSettlementEffectIdsMatch(params: JsonObject): unknown {
  return effectIdsMatch(
    typeof params.committed_effect_id === "string" ? params.committed_effect_id : null,
    requiredString(params.expected_effect_id, "expected_effect_id"),
  );
}

export function handleSettlementOpenTodoSemanticCheckpoint(params: JsonObject): unknown {
  return qualifiesOpenTodoSemanticCheckpoint(
    params.writeback,
    settlementIdentity(settlementIdentityInput(params.identity)),
  );
}

export function handleSettlementReceiptBoundReplayPhase(params: JsonObject): unknown {
  return receiptBoundReplayPhase({
    binding_kind: params.binding_kind === undefined
      ? undefined
      : requireStringLiteral(
          params.binding_kind,
          SETTLEMENT_BINDING_KINDS,
          "binding_kind",
          "binding_kind has an unsupported settlement binding kind",
        ),
    writeback_completes_binding: params.writeback_completes_binding === true,
    completion_receipt_present: params.completion_receipt_present === true,
    durable_writeback_present: params.durable_writeback_present === true,
    quota_spend_present: params.quota_spend_present === true,
  });
}

export function handleSettlementReceipt(params: JsonObject): unknown {
  return settlementReceipt(
    settlementIdentityInput(params.identity),
    settlementStepKind(params.step_kind, "step_kind"),
    typeof params.source_ref === "string" ? params.source_ref : undefined,
  );
}

export function handleSettlementBindGate(params: JsonObject): unknown {
  return settlementBindGate(settlementResultInput(params.result, "result"));
}

export function handleSettlementBindReduce(params: JsonObject): unknown {
  return settlementBindReduce(
    settlementResultInput(params.current, "current"),
    settlementResultInput(params.next, "next"),
  );
}

export function handleSettlementPlanPayload(params: JsonObject): unknown {
  return settlementPlanPayload(settlementPlanInput(params.plan, "plan"));
}

export function handleSettlementResultPayload(params: JsonObject): unknown {
  return settlementResultPayload(settlementResultInput(params.result, "result"));
}
