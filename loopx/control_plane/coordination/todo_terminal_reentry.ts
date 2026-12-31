import {settlementIdentity, settlementIdentityPayload, type JsonObject} from "../effect_program.ts";
import {jsonObject} from "../runtime_decode.ts";
import {AuthorityStoreProtocolError, canonicalAuthoritySha256, requireAuthorityStoreId} from "./authority_store_codec.ts";
import {canonicalTodoRecord} from "./todo_presentation.ts";
import type {CoordinationTodoTerminalLifecycleInput} from "./todo_terminal_lifecycle.ts";
import {registeredTodoMutationRejection} from "./todo_lifecycle_decision.ts";
import {evaluateTodoCompletionFence, localTodoCompletionIdentity, TODO_COMPLETION_FENCE_REQUEST_SCHEMA} from "../todos/completion_fence.ts";
import {selectTodoCompletionState, TODO_COMPLETION_STATE_REQUEST_SCHEMA} from "../todos/completion_state.ts";
import {resolveTodoCompletionPolicy} from "../todos/completion_policy.ts";

export function isLifecycleCloseout(input: CoordinationTodoTerminalLifecycleInput): boolean {
  return input.command === "complete" && input.requested_no_followup &&
    input.requested_completion_identity_source === "lifecycle_reentry";
}

export function requiresReentrySettlement(input: CoordinationTodoTerminalLifecycleInput): boolean {
  return input.requested_completion_turn_key !== localTodoCompletionIdentity(input.goal_id, input.todo_id);
}

/** Resolve historical quota identity from its durable receipt, never by parsing
 * an opaque completion key or treating missing history as unscoped work. */
export async function verifyReentrySettlement(runtimeRoot: string,
  input: CoordinationTodoTerminalLifecycleInput): Promise<JsonObject> {
  const {readQuotaSettlementSnapshot, readQuotaSettlementFromSnapshot,
    indexedEvents,
    isHistoricalNonCloseoutSuccessorReplanCompletion,
    QUOTA_SETTLEMENT_READBACK_REQUEST_SCHEMA} = await import("../quota/settlement_readback.ts");
  const snapshot = await readQuotaSettlementSnapshot(runtimeRoot, input.goal_id);
  const event = snapshot.events.find(event => {
    const details = jsonObject(event.details);
    const identity = jsonObject(details?.settlement_identity);
    const eventTodoId = event.todo_id ?? details?.todo_id;
    return event.agent_id === input.actor_agent_id &&
      (details?.settlement_effect_id === input.requested_completion_turn_key ||
        identity?.effect_id === input.requested_completion_turn_key ||
        (eventTodoId === input.todo_id && typeof event.run_id === "string" &&
          event.run_id === input.requested_completion_turn_key));
  });
  const turn = event?.run_id;
  const details = jsonObject(event?.details);
  const identity = jsonObject(details?.settlement_identity);
  const resolvedIdentity = typeof turn === "string" && input.actor_agent_id !== null
    ? settlementIdentity({goal_id: input.goal_id, agent_id: input.actor_agent_id,
      todo_id: input.todo_id, turn_instance_id: turn})
    : null;
  const expectedEffectId = resolvedIdentity?.effect_id ?? null;
  const matchesTurnKey = expectedEffectId !== null && (
    expectedEffectId === input.requested_completion_turn_key ||
    (turn === input.requested_completion_turn_key &&
      (details?.settlement_effect_id === expectedEffectId || identity?.effect_id === expectedEffectId))
  );
  if (typeof turn !== "string" || input.actor_agent_id === null || resolvedIdentity === null || !matchesTurnKey) {
    throw new AuthorityStoreProtocolError("Lifecycle closeout requires the original quota identity and settled receipts");
  }
  const readback = readQuotaSettlementFromSnapshot({schema_version: QUOTA_SETTLEMENT_READBACK_REQUEST_SCHEMA,
    runtime_root: runtimeRoot, goal_id: input.goal_id, agent_id: input.actor_agent_id,
    todo_id: input.todo_id, turn_instance_id: turn,
    infer_turn_instance_id: false, allow_unbound_binding: false}, snapshot);
  const historicalNonCloseoutSuccessorReplan = isHistoricalNonCloseoutSuccessorReplanCompletion(
    indexedEvents(snapshot, input.goal_id, input.actor_agent_id, turn),
    resolvedIdentity,
    jsonObject(readback.heartbeat_receipt),
    jsonObject(readback.completion_event),
    jsonObject(readback.writeback_event),
    jsonObject(readback.spend_event),
    jsonObject(readback.writeback_run),
    jsonObject(readback.spend_run),
  );
  if (
    jsonObject(jsonObject(readback.settlement)?.payload)?.ok !== true &&
    !historicalNonCloseoutSuccessorReplan
  ) {
    throw new AuthorityStoreProtocolError("Lifecycle closeout requires matching writeback and quota spend receipts");
  }
  return settlementIdentityPayload({goal_id: input.goal_id, agent_id: input.actor_agent_id,
    todo_id: input.todo_id, turn_instance_id: turn});
}

/** A migrated completion is already authoritative. Close only its continuation;
 * never manufacture a missing validation receipt or repeat the original work. */
export function prepareTerminalReentry(todo: JsonObject, input: CoordinationTodoTerminalLifecycleInput,
  hasActiveLease: boolean): JsonObject | null {
  const reject = (reason: string): never => {throw new AuthorityStoreProtocolError(reason);};
  const authority = registeredTodoMutationRejection(todo, input.actor_agent_id, input.registered_agents);
  if (authority !== null) reject(authority);
  if (hasActiveLease) reject("Lifecycle closeout cannot change a Todo with an active execution lease");
  if (input.user_update !== undefined || input.clear_claim || input.decision_outcome !== null ||
      input.successor_intents.length > 0 || input.linked_successor_todo_ids.length > 0 ||
      input.validation_receipt !== null || input.validation_declaration !== null ||
      input.completion_result != null || input.goal_acceptance_source_binding != null ||
      input.goal_acceptance_validation_receipts != null) {
    reject("Lifecycle closeout cannot alter completion evidence, ownership, results or successors");
  }
  for (const field of ["note", "evidence", "reason"] as const) {
    if (input[field] !== null && input[field] !== todo[field]) {
      reject(`Lifecycle closeout must preserve the original ${field}`);
    }
  }
  if (input.completion_policy_request !== null) {
    const policy = resolveTodoCompletionPolicy(input.completion_policy_request);
    if ((policy.effective_claimed_by !== null && policy.effective_claimed_by !== todo.claimed_by) ||
        policy.effective_next_claimed_by !== null || policy.effective_next_excluded_agents.length > 0 ||
        policy.linked_successor_id !== null || policy.self_merged ||
        input.completion_policy_request.next_agent_todo != null ||
        input.completion_policy_request.next_continuation_policy != null ||
        canonicalAuthoritySha256(policy.registered_agents) !== canonicalAuthoritySha256(input.registered_agents)) {
      reject("Lifecycle closeout cannot change completion policy");
    }
  }
  const fence = evaluateTodoCompletionFence({schema_version: TODO_COMPLETION_FENCE_REQUEST_SCHEMA,
    projection_source: "materialized", goal_id: input.goal_id, todo_id: input.todo_id, todo,
    requested_no_followup: true, requested_completion_turn_key: input.requested_completion_turn_key,
    requested_completion_identity_source: input.requested_completion_identity_source});
  if (fence.outcome === "replay") return null;
  const state = selectTodoCompletionState({schema_version: TODO_COMPLETION_STATE_REQUEST_SCHEMA, todo,
    requested_no_followup: true, has_successor: false, completion_identity_source: "lifecycle_reentry"});
  return {...todo, no_followup: true, completion_continuation: state.continuation,
    completion_recovery: state.recovery, completion_turn_key: input.requested_completion_turn_key,
    updated_at: input.now.toISOString().replace(/\.\d{3}Z$/u, "Z")};
}

export function evaluateSameTurnTerminalUpgradeFence(
  input: CoordinationTodoTerminalLifecycleInput,
  todo: JsonObject,
): boolean {
  const fence = evaluateTodoCompletionFence({
    schema_version: TODO_COMPLETION_FENCE_REQUEST_SCHEMA,
    projection_source: "materialized",
    goal_id: input.goal_id,
    todo_id: input.todo_id,
    todo,
    requested_no_followup: input.requested_no_followup,
    requested_completion_turn_key: input.requested_completion_turn_key,
    requested_completion_identity_source: input.requested_completion_identity_source,
  });
  return fence.outcome === "continue" && fence.reason === "same_turn_terminal_upgrade";
}

export interface UntypedCompletionRepairPlan {
  readonly todo: JsonObject;
  readonly successorTodoIds: readonly string[];
}

function validateUntypedCompletionRepairPolicy(
  request: JsonObject,
  input: CoordinationTodoTerminalLifecycleInput,
  todo: JsonObject,
): void {
  const allowedFields = new Set([
    "schema_version", "goal_id", "agent_model", "claimed_by", "registered_agents",
    "next_claimed_by", "next_agent_todo", "next_continuation_policy", "next_excluded_agents",
    "self_merged", "evidence", "linked_successors",
  ]);
  if (Object.keys(request).some((field) => !allowedFields.has(field))) {
    throw new AuthorityStoreProtocolError(
      "imported completion repair must not carry completion policy extensions",
    );
  }
  const policy = resolveTodoCompletionPolicy(request);
  if (request.goal_id !== input.goal_id ||
      canonicalAuthoritySha256(policy.registered_agents) !== canonicalAuthoritySha256(input.registered_agents) ||
      (policy.effective_claimed_by !== null && policy.effective_claimed_by !== (todo.claimed_by ?? null)) ||
      policy.effective_next_claimed_by !== null ||
      policy.effective_next_excluded_agents.length > 0 ||
      policy.self_merged ||
      policy.linked_successor_id !== null ||
      (request.next_agent_todo != null && request.next_agent_todo !== "") ||
      (request.next_continuation_policy != null && request.next_continuation_policy !== "") ||
      (Array.isArray(request.linked_successors) && request.linked_successors.length > 0) ||
      (request.evidence != null && request.evidence !== "")) {
    throw new AuthorityStoreProtocolError(
      "imported completion repair must not carry completion policy edits",
    );
  }
}

export function planUntypedCompletionRepair(
  todo: JsonObject,
  input: CoordinationTodoTerminalLifecycleInput,
  authorityOutcome: string,
): UntypedCompletionRepairPlan | null {
  if (input.command !== "complete" || input.requested_no_followup || todo.status !== "done") return null;
  const fence = evaluateTodoCompletionFence({
    schema_version: TODO_COMPLETION_FENCE_REQUEST_SCHEMA,
    projection_source: "materialized",
    goal_id: input.goal_id,
    todo_id: input.todo_id,
    todo,
    requested_no_followup: false,
    requested_completion_turn_key: input.requested_completion_turn_key,
    requested_completion_identity_source: input.requested_completion_identity_source,
  });
  if (fence.outcome !== "continue" || fence.reason !== "untyped_completion_repair") return null;

  const storedTurnKey = typeof todo.completion_turn_key === "string" ? todo.completion_turn_key : null;
  if (input.requested_completion_turn_key !== storedTurnKey) {
    throw new AuthorityStoreProtocolError("imported completion repair must preserve the stored completion_turn_key");
  }
  if (authorityOutcome !== "no_change") {
    throw new AuthorityStoreProtocolError("imported completion repair cannot apply a fresh authority transition");
  }
  if (input.user_update !== undefined || input.note !== null || input.evidence !== null ||
      input.reason !== null || input.decision_outcome !== null || input.clear_claim ||
      input.linked_successor_todo_ids.length > 0 ||
      input.successor_intents.length > 0 || input.completion_result != null ||
      input.validation_declaration !== null ||
      input.validation_receipt !== null || input.validation_source_provider_revision != null ||
      input.goal_acceptance_source_binding != null ||
      input.goal_acceptance_validation_receipts != null) {
    throw new AuthorityStoreProtocolError(
      "imported completion repair must not carry fresh completion content, policy, validation, or ownership edits",
    );
  }
  if (input.completion_policy_request !== null) {
    validateUntypedCompletionRepairPolicy(input.completion_policy_request, input, todo);
  }
  if (input.validation_declaration_sha256 != null &&
      input.validation_declaration_sha256 !== todo.completion_validation_sha256) {
    throw new AuthorityStoreProtocolError("imported completion repair must preserve the stored validation commitment");
  }
  const successorTodoIds = Array.isArray(todo.successor_todo_ids)
    ? todo.successor_todo_ids.map((value, index) => requireAuthorityStoreId(value, `todo.successor_todo_ids[${index}]`))
    : [];
  const completionState = selectTodoCompletionState({
    schema_version: TODO_COMPLETION_STATE_REQUEST_SCHEMA,
    todo,
    requested_no_followup: false,
    has_successor: successorTodoIds.length > 0,
    completion_identity_source: input.requested_completion_identity_source,
  });
  const target: JsonObject = {
    ...todo,
    completion_continuation: completionState.continuation,
    ...(completionState.recovery === null ? {} : {completion_recovery: completionState.recovery}),
  };
  canonicalTodoRecord(target, "imported completion repair");
  return {todo: target, successorTodoIds};
}
