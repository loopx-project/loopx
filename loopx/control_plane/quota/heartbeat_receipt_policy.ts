import { isDeepStrictEqual } from "node:util";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { type JsonObject, jsonObject, requireJsonObject } from "../runtime_decode.ts";

import {
  normalizeHeartbeatReplanObligationId,
  normalizeHeartbeatTodoId,
} from "./heartbeat_receipt_identity.ts";
import {
  SEMANTIC_REPLAN_REVIEW_FIELDS,
  mergeSemanticReplanGuardDetails,
  repairOrphanedIdentityUpgradeReplanGuard,
  hasOrphanedGuard,
  stripSemanticReplanCompanions,
} from "./semantic_replan_guard.ts";

export const HEARTBEAT_RECEIPT_SCHEMA_VERSION = "heartbeat_quota_receipt_v0";
const IDENTITY_CONFLICT_CODE = "heartbeat_receipt_identity_conflict";

function conflictError(message: string): EffectRuntimeRequestError {
  return new EffectRuntimeRequestError(message, IDENTITY_CONFLICT_CODE);
}

function trimmedString(value: unknown): string {
  if (value === null || value === undefined) return "";
  return String(value).trim();
}

function buildDetailsPatch(baseDetails: JsonObject, nextDetails: JsonObject): JsonObject {
  const set: JsonObject = {};
  for (const [key, entry] of Object.entries(nextDetails)) {
    if (!Object.hasOwn(baseDetails, key) || !isDeepStrictEqual(entry, baseDetails[key])) {
      set[key] = entry;
    }
  }
  const removals = Object.keys(baseDetails).filter((key) => !Object.hasOwn(nextDetails, key));
  return { set, delete: removals };
}

export function projectHeartbeatReceiptView(value: unknown): JsonObject {
  const input = requireJsonObject(value, "heartbeat receipt view request");
  const event = requireJsonObject(input.event, "heartbeat receipt event");
  const details = jsonObject(event.details) ?? {};
  const turnInstanceId = typeof input.turn_instance_id === "string" ? input.turn_instance_id : "";
  const status = typeof input.status === "string" ? input.status : "";

  const receipt: JsonObject = {
    schema_version: HEARTBEAT_RECEIPT_SCHEMA_VERSION,
    turn_instance_id: turnInstanceId,
    status,
    stall_observation: trimmedString(details.stall_observation) || "not_applicable",
    event_id: (event.event_id ?? null),
    recorded_at: (event.recorded_at ?? null),
  };
  if (details.closeout_required === true) {
    receipt.closeout_required = true;
  }
  if (Object.hasOwn(details, "admitted_directory_sha256")) {
    receipt.native_inbox_directory_bound = true;
  }
  if (details.takeover_original_event_id) {
    const completedTakeover = details.settlement_receipt_revision === "completed_lease_takeover";
    receipt.lease_takeover = {
      original_receipt_event_id: details.takeover_original_event_id,
      original_lease_epoch: (details.takeover_original_epoch ?? null),
      current_lease_epoch: (details.prepared_lease_epoch ?? null),
      ...(completedTakeover && details.takeover_completion_event_id
        ? { completion_event_id: details.takeover_completion_event_id }
        : {}),
      evidence_policy: completedTakeover
        ? "The completing owner's retired lease generation was verified against canonical completion authority. Settle this original Turn identity once without repeating work."
        : "Current ownership resumed the original Turn, not acceptance of old results. Read current requirements, dependencies and artifact revisions; reuse only evidence that remains valid, run affected validation, then settle this original identity once.",
    };
  }

  const settlementIdentity = jsonObject(input.settlement_identity);
  if (settlementIdentity) {
    receipt.settlement_identity = settlementIdentity;
    const workspaceCausality = jsonObject(input.delivery_workspace_causality);
    if (workspaceCausality) {
      receipt.delivery_workspace_causality = workspaceCausality;
    }
  } else {
    receipt.settlement_binding_owed = true;
    if (details.selection_required === true) {
      receipt.selection_required = true;
    }
  }

  const semanticReplanObligationId = normalizeHeartbeatReplanObligationId(
    details.semantic_replan_obligation_id,
  );
  if (semanticReplanObligationId) {
    receipt.semantic_replan_obligation_id = semanticReplanObligationId;
  }
  if (details.semantic_replan_capability_id) {
    receipt.semantic_replan_capability_guard = {
      schema_version: "semantic_replan_capability_guard_v0",
      capability_id: details.semantic_replan_capability_id,
      gap_id: (details.semantic_replan_gap_id ?? null),
      frontier_revision: (details.semantic_replan_frontier_revision ?? null),
    };
  }
  const pendingTodoId = normalizeHeartbeatTodoId(details.pending_action_selection_todo_id);
  if (pendingTodoId) {
    receipt.pending_action_selection = {
      todo_id: pendingTodoId,
      state: trimmedString(details.pending_action_selection_state) || "deferred",
      reason: trimmedString(details.pending_action_selection_reason) || "current_delivery_gate",
      settlement_bound: details.pending_action_selection_settlement_bound === true,
    };
  }
  return { receipt };
}

export function planTurnHeartbeatSettlementBind(value: unknown): JsonObject {
  const input = requireJsonObject(value, "turn heartbeat settlement bind request");
  const identity = requireJsonObject(input.identity, "settlement identity");
  const effectivePresent = input.effective_present === true;
  const observedMatches = input.observed_matches === true;
  const effectiveDetails = jsonObject(input.effective_details) ?? {};
  const dispatchFields = jsonObject(input.dispatch_fields) ?? {};
  const reboundLeaseFields = jsonObject(input.rebound_lease_fields);
  const taskLeaseEpoch = input.task_lease_epoch ?? null;
  const preparedLeaseRequired = input.prepared_lease_required === true;
  const semanticReplanGuardScoped = input.semantic_replan_guard_scoped === true;
  const rawSemanticObligation = input.semantic_replan_obligation_id ?? null;
  const normalizedSemanticObligation = normalizeHeartbeatReplanObligationId(rawSemanticObligation);
  const capabilityGuard = jsonObject(input.semantic_replan_capability_guard);

  if (rawSemanticObligation !== null && normalizedSemanticObligation === null) {
    throw new EffectRuntimeRequestError("Turn semantic replan obligation id is malformed");
  }
  if (
    semanticReplanGuardScoped &&
    capabilityGuard !== null &&
    normalizedSemanticObligation === null
  ) {
    throw new EffectRuntimeRequestError(
      "Turn semantic replan capability guard requires a selected obligation",
    );
  }

  let preservedDetails: JsonObject = {};
  if (effectivePresent && observedMatches) {
    preservedDetails = { ...effectiveDetails };
    const leaseUnchanged =
      reboundLeaseFields === null ||
      (Object.entries(reboundLeaseFields).every(([k, v]) =>
        isDeepStrictEqual(effectiveDetails[k], v),
      ) &&
        (taskLeaseEpoch !== null || !Object.hasOwn(effectiveDetails, "prepared_lease_epoch")));
    const bindingUnchanged = leaseUnchanged && Object.keys(dispatchFields).length === 0;
    if (!semanticReplanGuardScoped) {
      if (bindingUnchanged) return { unchanged: true };
    } else if (Object.hasOwn(effectiveDetails, "semantic_replan_obligation_id")) {
      const rawExisting = effectiveDetails.semantic_replan_obligation_id;
      const existingGuard = normalizeHeartbeatReplanObligationId(rawExisting);
      if (trimmedString(rawExisting) && existingGuard === null) {
        throw conflictError("Turn heartbeat receipt has a malformed semantic replan guard");
      }
      if (existingGuard !== normalizedSemanticObligation) {
        throw conflictError("Turn heartbeat receipt belongs to another semantic replan guard");
      }
      if (
        capabilityGuard !== null &&
        (
          [
            ["semantic_replan_capability_id", "capability_id"],
            ["semantic_replan_gap_id", "gap_id"],
            ["semantic_replan_frontier_revision", "frontier_revision"],
          ] as const
        ).some(([source, field]) => !isDeepStrictEqual(effectiveDetails[source], capabilityGuard[field]))
      ) {
        throw conflictError("Turn heartbeat receipt belongs to another capability guard");
      }
      if (bindingUnchanged) return { unchanged: true };
    }
  }

  const requestSubject = jsonObject(identity.request_subject);
  const workLaneObligationId = trimmedString(identity.work_lane_obligation_id);
  const todoId = trimmedString(identity.todo_id);
  let details: JsonObject = {
    ...preservedDetails,
    ...dispatchFields,
    turn_instance_id: (identity.turn_instance_id ?? ""),
    todo_id: todoId,
    replan_obligation_id: trimmedString(identity.replan_obligation_id),
    ...(requestSubject ?? {}),
    ...(workLaneObligationId ? { work_lane_obligation_id: workLaneObligationId } : {}),
    settlement_effect_id: (identity.effect_id ?? ""),
    stall_observation: "not_applicable",
    source: "loopx_turn_run_once",
  };
  if (!observedMatches) {
    Object.assign(details, jsonObject(input.admission_review_details) ?? {});
    const resumeDetails = jsonObject(input.admission_resume_details);
    const nextActionDetails = jsonObject(input.admission_next_action_details);
    if (resumeDetails) details = { ...details, ...resumeDetails };
    if (nextActionDetails) details = { ...details, ...nextActionDetails };
  }
  if (todoId && (preparedLeaseRequired || reboundLeaseFields !== null)) {
    details.prepared_lease_required = true;
  }
  if (reboundLeaseFields !== null) {
    details = { ...details, ...reboundLeaseFields };
    if (taskLeaseEpoch === null) {
      delete details.prepared_lease_epoch;
    }
  }
  if (semanticReplanGuardScoped) {
    if (
      capabilityGuard !== null &&
      SEMANTIC_REPLAN_REVIEW_FIELDS.some((field) => Object.hasOwn(details, field))
    ) {
      throw conflictError("Turn heartbeat receipt belongs to a review guard");
    }
    details.semantic_replan_obligation_id = normalizedSemanticObligation ?? "";
    if (capabilityGuard !== null) {
      if (!capabilityGuard.capability_id || !capabilityGuard.gap_id || !capabilityGuard.frontier_revision) {
        throw conflictError("Incomplete semantic replan capability guard");
      }
      details.semantic_replan_capability_id = (capabilityGuard.capability_id ?? null);
      details.semantic_replan_gap_id = (capabilityGuard.gap_id ?? null);
      details.semantic_replan_frontier_revision = (capabilityGuard.frontier_revision ??
        null);
    } else if (normalizedSemanticObligation === null) {
      details = stripSemanticReplanCompanions(details);
    }
  }
  const spendSource = effectiveDetails.quota_spend_source ?? input.quota_spend_source ?? null;
  if (spendSource !== null) {
    details.quota_spend_source = spendSource;
  }
  return {
    unchanged: false,
    details_patch: buildDetailsPatch(preservedDetails, details),
  };
}

export function planPendingActionSelectionRetention(value: unknown): JsonObject {
  const input = requireJsonObject(value, "pending action selection retention request");
  const normalizedTodoId = normalizeHeartbeatTodoId(input.todo_id);
  if (normalizedTodoId === null) {
    throw conflictError("pending heartbeat action selection requires a legal Todo id");
  }
  const normalizedReason = trimmedString(input.reason) || "current_delivery_gate";
  const effectiveDetails = jsonObject(input.effective_details) ?? {};
  if (
    normalizeHeartbeatTodoId(effectiveDetails.pending_action_selection_todo_id) ===
      normalizedTodoId &&
    trimmedString(effectiveDetails.pending_action_selection_reason) === normalizedReason
  ) {
    return { unchanged: true };
  }
  const retainedDetails: JsonObject = {
    ...effectiveDetails,
    pending_action_selection_todo_id: normalizedTodoId,
    pending_action_selection_state: "deferred",
    pending_action_selection_reason: normalizedReason,
    settlement_effect_id: "",
    todo_id: "",
    replan_obligation_id: "",
  };
  return {
    unchanged: false,
    details_patch: buildDetailsPatch(effectiveDetails, retainedDetails),
  };
}

export function planIdentitylessReceiptUpgrade(value: unknown): JsonObject {
  const input = requireJsonObject(value, "identityless receipt upgrade request");
  const effective = requireJsonObject(input.effective, "effective receipt event");
  const effectiveDetails = jsonObject(effective.details) ?? {};
  const incomingDetails = jsonObject(input.incoming_details) ?? {};
  const turnInstanceId = typeof input.turn_instance_id === "string" ? input.turn_instance_id : "";
  const normalizedTodoId = trimmedString(input.todo_id);
  const normalizedReplanId = normalizeHeartbeatReplanObligationId(input.replan_obligation_id);
  const normalizedEffectId = trimmedString(input.settlement_effect_id);
  const requiredSemanticObligation = normalizeHeartbeatReplanObligationId(
    input.required_semantic_replan_obligation_id,
  );
  if (
    input.required_semantic_replan_obligation_id !== null &&
    input.required_semantic_replan_obligation_id !== undefined &&
    requiredSemanticObligation === null
  ) {
    throw conflictError("heartbeat receipt upgrade requires a valid semantic replan obligation");
  }

  if (requiredSemanticObligation !== null) {
    const selectedSemantic = normalizeHeartbeatReplanObligationId(
      effectiveDetails.semantic_replan_obligation_id,
    );
    if (selectedSemantic !== requiredSemanticObligation) {
      throw conflictError(
        "heartbeat receipt semantic replan guard conflicts with the requested successor obligation",
      );
    }
    if (
      !(
        effectiveDetails.interaction_mode === "autonomous_replan" &&
        effectiveDetails.ok === true &&
        effectiveDetails.should_run === true &&
        effectiveDetails.must_attempt_work === true &&
        effectiveDetails.delivery_allowed === false &&
        effectiveDetails.quiet_noop_allowed === false
      )
    ) {
      throw conflictError("heartbeat receipt did not admit an autonomous replan successor");
    }
  }

  const existingBinding = jsonObject(input.existing_binding);
  const expectedBinding = requireJsonObject(input.expected_binding, "expected binding");
  if (existingBinding !== null) {
    const sameBinding =
      existingBinding.binding_kind === expectedBinding.binding_kind &&
      existingBinding.binding_id === expectedBinding.binding_id &&
      existingBinding.effect_id === expectedBinding.effect_id;
    if (!sameBinding) {
      let conflictTarget = "current settlement binding";
      if (
        existingBinding.binding_kind === "todo" &&
        expectedBinding.binding_kind === "todo"
      ) {
        conflictTarget = "current selected Todo";
      } else if (
        existingBinding.binding_kind === "autonomous_replan" &&
        expectedBinding.binding_kind === "autonomous_replan"
      ) {
        conflictTarget = "current autonomous replan obligation";
      }
      throw conflictError(
        `heartbeat receipt settlement identity conflicts with the ${conflictTarget}`,
      );
    }
    if (trimmedString(effectiveDetails.settlement_effect_id)) {
      const matching = Array.isArray(input.matching) ? (input.matching as JsonObject[]) : [];
      const effectiveIndex =
        typeof input.effective_index === "number" ? input.effective_index : -1;
      const repairedDetails = repairOrphanedIdentityUpgradeReplanGuard(
        effective,
        matching,
        effectiveIndex,
      );
      if (repairedDetails !== null) {
        return {
          action: "repair",
          details_patch: buildDetailsPatch(effectiveDetails, repairedDetails),
        };
      }
      return { action: "replay" };
    }
  }

  const upgradeBase: JsonObject = { ...effectiveDetails, ...incomingDetails };
  const correctedDetails = mergeSemanticReplanGuardDetails(effectiveDetails, incomingDetails);
  correctedDetails.turn_instance_id = turnInstanceId;
  correctedDetails.todo_id = normalizedTodoId;
  correctedDetails.replan_obligation_id = normalizedReplanId ?? "";
  correctedDetails.settlement_effect_id = normalizedEffectId;
  correctedDetails.settlement_receipt_revision = "identity_upgrade";
  return {
    action: "upgrade",
    details_patch: buildDetailsPatch(upgradeBase, correctedDetails),
  };
}


export function planHeartbeatReceipt(input: JsonObject): JsonObject {
  switch (input.operation) {
    case "bind": return planTurnHeartbeatSettlementBind(input);
    case "retain": return planPendingActionSelectionRetention(input);
    case "upgrade": return planIdentitylessReceiptUpgrade(input);
    case "view": return projectHeartbeatReceiptView(input);
    case "repair": {
      const effective = requireJsonObject(input.effective, "effective receipt");
      const details = requireJsonObject(effective.details, "effective receipt details");
      if (!hasOrphanedGuard(details)) return {orphaned: false};
      if (!Array.isArray(input.matching)) return {orphaned: true};
      const repaired = repairOrphanedIdentityUpgradeReplanGuard(
        effective, input.matching.map(row => requireJsonObject(row, "receipt")),
        Number.isInteger(input.effective_index) ? Number(input.effective_index) : -1,
      );
      return {orphaned: true, details_patch: repaired && buildDetailsPatch(details, repaired)};
    }
    default: throw new EffectRuntimeRequestError("unknown heartbeat receipt operation");
  }
}
