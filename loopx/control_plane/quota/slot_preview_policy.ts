import type {JsonObject, JsonValue} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {requireJsonObject} from "../runtime_decode.ts";
import {
  resolveMissingDeliveryWorkspace,
  resolveSettlementWorkspaceRequirement,
} from "./settlement_workspace_causality.ts";

const agentWorkspaceRepairAction = "agent_workspace_repair";
const defaultSlotSpendSource = "heartbeat";
const visibleGoalSlotSpendSource = "visible-goal";
const terminalNoFollowupState = "terminal_no_followup";
const deliveryCompletionSpendStates = new Set([
  "waiting",
  "focus_wait",
  "operator_gate",
  "eligible",
]);
const accountingProjectionSchemaVersion = "quota_slot_accounting_projection_v0";
const rollingWindowNote =
  "before -> after is a same-status-payload projection. Later quota status "
  + "recomputes spent_slots from quota_slot_spent events still inside window_hours, "
  + "so the visible total can stay flat or decrease as older spends expire; that "
  + "does not replay or undo the appended settlement event.";

function isPlainObject(value: unknown): value is JsonObject {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function optionalString(value: unknown): string | null {
  if (value === null || value === undefined) {
    return null;
  }
  const text = String(value);
  return text.length > 0 ? text : null;
}

function intOrDefault(value: unknown, fallback: number): number {
  if (typeof value === "number" && Number.isInteger(value)) {
    return value;
  }
  if (typeof value === "string") {
    const trimmed = value.trim();
    if (/^[+-]?\d+$/.test(trimmed)) {
      const parsed = Number.parseInt(trimmed, 10);
      if (Number.isSafeInteger(parsed)) {
        return parsed;
      }
    }
  }
  return fallback;
}

export function buildPreviewFailurePayload(params: {
  readonly goalId: string;
  readonly slots: number;
  readonly agentId: string | null;
  readonly reason: JsonValue;
  readonly extra?: JsonObject | null;
}): JsonObject {
  const payload: JsonObject = {
    ok: false,
    mode: "spend-slot",
    dry_run: true,
    goal_id: params.goalId,
    slots: params.slots,
    agent_id: params.agentId,
    appended: false,
    registry_mutated: false,
    reason: params.reason,
    after: null,
  };
  if (params.extra) {
    Object.assign(payload, params.extra);
  }
  return payload;
}

export function workspaceRequirementValue(
  requirementPayload: JsonObject | null,
  causality: JsonObject | null,
): string {
  const fromRequirement = optionalString(requirementPayload?.requirement);
  if (fromRequirement) {
    return fromRequirement;
  }
  return optionalString(causality?.requirement) ?? "";
}

export function workspaceRepairBlocksSpend(params: {
  readonly effectiveAction: string;
  readonly workspaceRepairAllowed: boolean;
  readonly deliveryWorkspaceValidated: boolean;
  readonly hasDeliveryRun: boolean;
  readonly hasSettlementIdentity: boolean;
  readonly workspaceRequirement: string;
}): boolean {
  const settlementDoesNotRequireWorkspace =
    params.hasDeliveryRun
    && params.hasSettlementIdentity
    && params.workspaceRequirement === "not_required";
  return (
    params.effectiveAction === agentWorkspaceRepairAction
    && params.workspaceRepairAllowed
    && !params.deliveryWorkspaceValidated
    && !settlementDoesNotRequireWorkspace
  );
}

export function evaluateMissingDeliveryWorkspacePreview(params: {
  readonly causality: JsonObject | null;
  readonly requirementPayload: JsonObject | null;
  readonly deliveryWorkspace: JsonObject | null;
  readonly hasDeliveryWorkspaceIdentity: boolean;
  readonly goalId: string;
  readonly slots: number;
  readonly agentId: string | null;
}): JsonObject | null {
  if (params.hasDeliveryWorkspaceIdentity) {
    return null;
  }
  const requirement = workspaceRequirementValue(
    params.requirementPayload,
    params.causality,
  );
  if (!requirement || requirement === "not_required") {
    return null;
  }
  const resolution = resolveMissingDeliveryWorkspace(params.causality);
  if (resolution !== null && resolution.decision === "omit_snapshot") {
    return null;
  }
  const reason =
    resolution !== null && resolution.decision === "require_snapshot"
      ? `quota spend requires a valid delivery workspace snapshot for settlement causality requirement ${requirement}`
      : "quota spend requires an explicit Todo delivery contract; declare "
        + "repository/write requirements or mark the Todo as explicit "
        + "non-delivery, then retry the same settlement";
  return buildPreviewFailurePayload({
    goalId: params.goalId,
    slots: params.slots,
    agentId: params.agentId,
    reason,
    extra: {
      delivery_workspace: params.deliveryWorkspace,
      delivery_workspace_causality: params.causality,
      settlement_workspace_requirement: params.requirementPayload,
      delivery_workspace_resolution: resolution,
      delivery_workspace_validated: false,
    },
  });
}

function evaluateWorkspacePreview(input: JsonObject): JsonObject {
  const goalId = String(input.goal_id ?? "");
  const slots = intOrDefault(input.slots, 1);
  const agentId = typeof input.agent_id === "string" ? input.agent_id : null;
  const causality = isPlainObject(input.causality) ? input.causality : null;
  const settlementBindingKind =
    typeof input.settlement_binding_kind === "string"
      ? input.settlement_binding_kind
      : null;
  const legacyEvidence = isPlainObject(input.legacy_settlement_evidence)
    ? input.legacy_settlement_evidence
    : null;
  const hasDeliveryRun = input.has_delivery_run === true;
  const rawDeliveryWorkspace = isPlainObject(input.delivery_workspace)
    ? input.delivery_workspace
    : null;
  const hasDeliveryWorkspaceIdentity = input.has_delivery_workspace_identity === true;
  const deliveryWorkspaceGuard = isPlainObject(input.delivery_workspace_guard)
    ? input.delivery_workspace_guard
    : null;
  const safeBypassRequested = input.safe_bypass_requested === true;
  const beforeEffectiveAction = String(input.before_effective_action ?? "");
  const beforeWorkspaceRepairAllowed = input.before_workspace_repair_allowed === true;

  const requirementPayload: JsonObject | null =
    settlementBindingKind !== null
      ? resolveSettlementWorkspaceRequirement(
          causality,
          settlementBindingKind,
          legacyEvidence,
        )
      : null;

  if (safeBypassRequested && !hasDeliveryRun) {
    return {
      failure_preview: buildPreviewFailurePayload({
        goalId,
        slots,
        agentId,
        reason:
          "safe-bypass quota spend requires a latest unspent Turn settlement writeback",
      }),
      delivery_workspace: null,
      delivery_workspace_causality: causality,
      settlement_workspace_requirement: requirementPayload,
      delivery_workspace_validated: false,
    };
  }

  const missingPreview = evaluateMissingDeliveryWorkspacePreview({
    causality,
    requirementPayload,
    deliveryWorkspace: rawDeliveryWorkspace,
    hasDeliveryWorkspaceIdentity,
    goalId,
    slots,
    agentId,
  });
  if (missingPreview !== null) {
    return {
      failure_preview: missingPreview,
      delivery_workspace: null,
      delivery_workspace_causality: causality,
      settlement_workspace_requirement: requirementPayload,
      delivery_workspace_validated: false,
    };
  }

  const requirementValue = workspaceRequirementValue(requirementPayload, causality);
  const deliveryWorkspace =
    hasDeliveryWorkspaceIdentity && requirementValue !== "not_required"
      ? rawDeliveryWorkspace
      : null;

  if (hasDeliveryRun && deliveryWorkspace !== null && deliveryWorkspaceGuard !== null) {
    return {
      failure_preview: buildPreviewFailurePayload({
        goalId,
        slots,
        agentId,
        reason: (deliveryWorkspaceGuard.reason ?? null) as JsonValue,
        extra: {
          workspace_guard: deliveryWorkspaceGuard,
          delivery_workspace: deliveryWorkspace,
          delivery_workspace_causality: causality,
          delivery_workspace_validated: false,
        },
      }),
      delivery_workspace: null,
      delivery_workspace_causality: causality,
      settlement_workspace_requirement: requirementPayload,
      delivery_workspace_validated: false,
    };
  }

  const deliveryWorkspaceValidated = deliveryWorkspace !== null;
  if (
    workspaceRepairBlocksSpend({
      effectiveAction: beforeEffectiveAction,
      workspaceRepairAllowed: beforeWorkspaceRepairAllowed,
      deliveryWorkspaceValidated,
      hasDeliveryRun,
      hasSettlementIdentity: settlementBindingKind !== null,
      workspaceRequirement: requirementValue,
    })
  ) {
    return {
      failure_preview: buildPreviewFailurePayload({
        goalId,
        slots,
        agentId,
        reason:
          "agent workspace guard requires moving to an independent "
          + "worktree and rerunning quota should-run before quota spend",
        extra: {
          delivery_workspace: deliveryWorkspace,
          delivery_workspace_causality: causality,
          delivery_workspace_validated: false,
        },
      }),
      delivery_workspace: null,
      delivery_workspace_causality: causality,
      settlement_workspace_requirement: requirementPayload,
      delivery_workspace_validated: false,
    };
  }

  return {
    failure_preview: null,
    delivery_workspace: deliveryWorkspace,
    delivery_workspace_causality: causality,
    settlement_workspace_requirement: requirementPayload,
    delivery_workspace_validated: deliveryWorkspaceValidated,
  };
}

function buildSuccessPayload(input: JsonObject): JsonObject {
  const goalId = String(input.goal_id ?? "");
  const slots = intOrDefault(input.slots, 1);
  const agentId = typeof input.agent_id === "string" ? input.agent_id : null;
  const beforeState = input.before_state === null || input.before_state === undefined
    ? "None"
    : String(input.before_state);
  const afterState = input.after_state === null || input.after_state === undefined
    ? "None"
    : String(input.after_state);
  const deliveryCompletionSpend = input.delivery_completion_spend === true;
  const deliveryRun = isPlainObject(input.delivery_completion_run)
    ? input.delivery_completion_run
    : null;
  const deliveryClassification = deliveryRun
    ? (deliveryRun.classification === null || deliveryRun.classification === undefined
        ? "None"
        : String(deliveryRun.classification))
    : "None";

  const reason =
    deliveryCompletionSpend && deliveryRun !== null
      ? `dry-run preview: spending ${slots} slot(s) accounts for latest validated delivery ${deliveryClassification} after current ${beforeState} guard`
      : `dry-run preview: spending ${slots} slot(s) would move ${goalId} from ${beforeState} to ${afterState}`;

  return {
    ok: true,
    mode: "spend-slot",
    dry_run: true,
    goal_id: goalId,
    slots,
    agent_id: agentId,
    appended: false,
    registry_mutated: false,
    would_throttle: input.after_state === "throttled",
    reason,
    accounting_projection: {
      schema_version: accountingProjectionSchemaVersion,
      settlement_event_semantics: "append_only",
      spent_slots_semantics: "rolling_window_aggregate",
      before_after_semantics: "same_status_payload_projection",
      window_hours: intOrDefault(input.window_hours, 0),
    },
    rolling_window_note: rollingWindowNote,
    todo_id: (input.todo_id ?? null) as JsonValue,
    replan_obligation_id: (input.replan_obligation_id ?? null) as JsonValue,
    turn_instance_id: (input.turn_instance_id ?? null) as JsonValue,
    settlement_identity: (input.settlement_identity ?? null) as JsonValue,
    settlement_result: (input.settlement_result ?? null) as JsonValue,
    safe_bypass_spend: input.safe_bypass_spend === true,
    self_repair_spend: input.self_repair_spend === true,
    capability_repair_spend: input.capability_repair_spend === true,
    delivery_completion_spend: deliveryCompletionSpend,
    delivery_run_generated_at: deliveryRun ? ((deliveryRun.generated_at ?? null) as JsonValue) : null,
    delivery_run_classification: deliveryRun ? ((deliveryRun.classification ?? null) as JsonValue) : null,
    delivery_run_agent_id: (input.delivery_run_agent_id ?? null) as JsonValue,
    delivery_run_recommended_action: deliveryRun
      ? ((deliveryRun.recommended_action ?? null) as JsonValue)
      : null,
    delivery_workspace: (input.delivery_workspace ?? null) as JsonValue,
    delivery_workspace_causality: (input.delivery_workspace_causality ?? null) as JsonValue,
    settlement_workspace_requirement: (input.settlement_workspace_requirement ?? null) as JsonValue,
    delivery_workspace_validated: input.delivery_workspace_validated === true,
  };
}

function evaluateSettlementPolicy(input: JsonObject): JsonObject {
  const operation = input.operation;
  if (operation === "todo_binding_error") {
    const source = String(input.source ?? "");
    const requestedTodoId = optionalString(input.requested_todo_id);
    const requestedReplanId = optionalString(input.requested_replan_obligation_id);
    const hasIdentity = input.has_settlement_identity === true;
    if (hasIdentity) {
      const expectedTodoId = optionalString(input.identity_todo_id);
      const expectedReplanId = optionalString(input.identity_replan_obligation_id);
      if (requestedTodoId !== expectedTodoId || requestedReplanId !== expectedReplanId) {
        const bindingKind = String(input.identity_binding_kind ?? "");
        const bindingId = String(input.identity_binding_id ?? "");
        return {
          error:
            `quota spend binding does not match the original settlement identity: expected ${bindingKind}=${bindingId}`,
        };
      }
      return {error: null};
    }
    const selectedTodoId = optionalString(input.selected_todo_id);
    if (requestedTodoId && selectedTodoId && requestedTodoId !== selectedTodoId) {
      return {
        error:
          `quota spend todo binding mismatch: selected todo is ${selectedTodoId} `
          + `but --todo-id is ${requestedTodoId}; complete or update the selected todo first, or record a replan`,
      };
    }
    if (
      source === defaultSlotSpendSource
      && input.normal_delivery_allowed === true
      && selectedTodoId
      && !requestedTodoId
    ) {
      return {
        error:
          `quota spend requires --todo-id ${selectedTodoId} for heartbeat `
          + "delivery so the accounted turn is bound to the selected todo",
      };
    }
    return {error: null};
  }

  if (operation === "unbound_visible_goal_failure") {
    const source = String(input.source ?? "");
    const selectedTodoId = optionalString(input.selected_todo_id);
    if (
      source !== visibleGoalSlotSpendSource
      || input.normal_delivery_allowed !== true
      || !selectedTodoId
    ) {
      return {failure: null};
    }
    const requestedTodoId = optionalString(input.requested_todo_id);
    const requestedReplanId = optionalString(input.requested_replan_obligation_id);
    const turnInstanceId = optionalString(input.turn_instance_id);
    let reason: string | null = null;
    if (Boolean(requestedTodoId) === Boolean(requestedReplanId)) {
      reason =
        "visible Goal settlement requires exactly one todo_id or "
        + "replan_obligation_id binding";
    } else if (!turnInstanceId) {
      reason =
        `visible Goal settlement for selected Todo ${selectedTodoId} `
        + "requires turn_instance_id from quota should-run; rerun the guard with --begin-turn";
    }
    if (reason === null) {
      return {failure: null};
    }
    return {
      failure: {
        kind: "identity_mismatch",
        step_kind: "validation",
        reason,
        details: {
          source,
          selected_todo_id: selectedTodoId,
          requested_todo_id: requestedTodoId,
          requested_replan_obligation_id: requestedReplanId,
          turn_instance_id: turnInstanceId,
        },
      },
    };
  }

  if (operation === "admits_delivery_completion_spend_state") {
    const state = String(input.before_state ?? "");
    if (deliveryCompletionSpendStates.has(state)) {
      return {admitted: true};
    }
    if (state !== terminalNoFollowupState) {
      return {admitted: false};
    }
    return {
      admitted:
        input.binding_kind === "autonomous_replan"
        && input.writeback_committed === true
        && input.spend_committed !== true,
    };
  }

  if (operation === "closeout_no_spend_reason") {
    const closeoutKind = optionalString(input.closeout_kind);
    if (closeoutKind === "capability_duty_retired_no_spend") {
      return {
        reason:
          "this exact capability duty was retired and must not consume a quota slot; "
          + "reassess the current frontier in a new Turn",
      };
    }
    if (closeoutKind === "typed_blocked_writeback_no_spend") {
      return {
        reason:
          "this Turn already closed with an exact typed blocked writeback "
          + "and must not consume a quota slot; retry the Todo only after "
          + "its external blocker changes or a bounded backoff",
      };
    }
    return {reason: null};
  }

  throw new EffectRuntimeRequestError(
    `unsupported slot preview settlement operation: ${String(operation)}`,
    "invalid_request",
  );
}

export function evaluateSlotPreviewPolicy(params: unknown): JsonObject {
  const input = requireJsonObject(params, "slot preview policy request");
  const action = input.action;
  if (action === "evaluate_workspace_preview") {
    return evaluateWorkspacePreview(input);
  }
  if (action === "missing_delivery_workspace_preview") {
    const preview = evaluateMissingDeliveryWorkspacePreview({
      causality: isPlainObject(input.causality) ? input.causality : null,
      requirementPayload: isPlainObject(input.requirement_payload)
        ? input.requirement_payload
        : null,
      deliveryWorkspace: isPlainObject(input.delivery_workspace)
        ? input.delivery_workspace
        : null,
      hasDeliveryWorkspaceIdentity: input.has_delivery_workspace_identity === true,
      goalId: String(input.goal_id ?? ""),
      slots: intOrDefault(input.slots, 1),
      agentId: typeof input.agent_id === "string" ? input.agent_id : null,
    });
    return {preview};
  }
  if (action === "workspace_repair_blocks_spend") {
    return {
      blocks: workspaceRepairBlocksSpend({
        effectiveAction: String(input.effective_action ?? ""),
        workspaceRepairAllowed: input.workspace_repair_allowed === true,
        deliveryWorkspaceValidated: input.delivery_workspace_validated === true,
        hasDeliveryRun: input.has_delivery_run === true,
        hasSettlementIdentity: input.has_settlement_identity === true,
        workspaceRequirement: String(input.workspace_requirement ?? ""),
      }),
    };
  }
  if (action === "build_success_payload") {
    return {payload: buildSuccessPayload(input)};
  }
  if (action === "evaluate_settlement_policy") {
    return evaluateSettlementPolicy(input);
  }
  throw new EffectRuntimeRequestError(
    `unsupported slot preview policy action: ${String(action)}`,
    "invalid_request",
  );
}
