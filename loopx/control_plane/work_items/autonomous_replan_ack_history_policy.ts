/**
 * TypeScript single-authority policy for GoalRef ownership filtering and
 * receipt-bound rollout history writeback order
 * (`work_item.autonomous_replan_ack_history.project`).
 *
 * Reuses `parseExactGoalRef` from `goals/goal_instance_identity.ts` so alias
 * owners (no `goal_ref`) and exact GoalRef owners share one canonical identity
 * rule across TypeScript and Python.
 */

import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { parseExactGoalRef } from "../goals/goal_instance_identity.ts";
import {
  requireJsonObject,
  requireStringLiteral,
  type JsonObject,
} from "../runtime_decode.ts";

export const AUTONOMOUS_REPLAN_ACK_HISTORY_REQUEST_SCHEMA =
  "autonomous_replan_ack_history_policy_request_v0";
export const AUTONOMOUS_REPLAN_ACK_HISTORY_RESULT_SCHEMA =
  "autonomous_replan_ack_history_policy_result_v0";

const POLICY_OPERATIONS = [
  "drop_unowned",
  "attach_writeback_order",
  "admission_event_index",
  "source_run_index",
  "expected_todo_receipt",
  "writeback_event_is_bound",
  "original_writeback_event_index",
] as const;

export interface WireGoalRef {
  readonly goal_id: string;
  readonly goal_instance_id: string;
}

function isPlainObject(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function arrayOfObjects(value: unknown): JsonObject[] {
  if (!Array.isArray(value)) return [];
  return value.filter(isPlainObject);
}

function bindingText(value: unknown): string {
  if (value === null || value === undefined || value === false) return "";
  if (typeof value === "string") return value.trim();
  if (typeof value === "boolean") return value ? "True" : "";
  return String(value).trim();
}

function eventDetails(event: JsonObject): JsonObject {
  return isPlainObject(event.details) ? event.details : {};
}

export function parsedExactGoalRef(value: unknown): WireGoalRef | null {
  const parsed = parseExactGoalRef(value);
  if (parsed.kind !== "parsed") return null;
  return {
    goal_id: parsed.value.goalId.value,
    goal_instance_id: parsed.value.goalInstanceId.value,
  };
}

export function resolveOwnerGoalRef(
  goalRef: unknown,
  goalId: string,
): WireGoalRef | null {
  if (goalRef === null || goalRef === undefined) return null;
  const owner = parsedExactGoalRef(goalRef);
  if (owner === null || owner.goal_id !== bindingText(goalId)) {
    throw new EffectRuntimeRequestError(
      "historical ACK GoalRef does not match goal_id",
    );
  }
  return owner;
}

export function recordOwnedByGoalRef(
  record: JsonObject,
  owner: WireGoalRef | null,
): boolean {
  const hasGoalRef = Object.prototype.hasOwnProperty.call(record, "has_goal_ref")
    ? record.has_goal_ref === true
    : Object.prototype.hasOwnProperty.call(record, "goal_ref");
  if (owner === null) {
    return !hasGoalRef;
  }
  if (!hasGoalRef) {
    return false;
  }
  const parsed = parsedExactGoalRef(record.goal_ref);
  return (
    parsed !== null &&
    parsed.goal_id === owner.goal_id &&
    parsed.goal_instance_id === owner.goal_instance_id
  );
}

export function dropUnownedRecordedReplanAcks(
  runs: JsonObject[],
  goalId: string,
  goalRef: unknown,
): { kept_indexes: number[]; changed: boolean } {
  const owner = resolveOwnerGoalRef(goalRef, goalId);
  const keptIndexes: number[] = [];
  let changed = false;
  for (let index = 0; index < runs.length; index += 1) {
    const run = runs[index];
    if (run.ack_recorded === true && !recordOwnedByGoalRef(run, owner)) {
      changed = true;
      continue;
    }
    keptIndexes.push(index);
  }
  return { kept_indexes: keptIndexes, changed };
}

export function findAdmissionEventIndex(
  events: JsonObject[],
  params: {
    goalId: string;
    agentId: string;
    turnInstanceId: string;
    recordedAt: string;
    owner: WireGoalRef | null;
    eventId: string | null;
  },
): number | null {
  const { goalId, agentId, turnInstanceId, recordedAt, owner, eventId } = params;
  if (!turnInstanceId || (!eventId && !recordedAt)) {
    return null;
  }
  for (let index = 0; index < events.length; index += 1) {
    const event = events[index];
    if (!recordOwnedByGoalRef(event, owner)) continue;
    if (
      event.event_kind === "quota_should_run" &&
      event.goal_id === goalId &&
      event.agent_id === agentId &&
      event.run_id === turnInstanceId &&
      (eventId ? event.event_id === eventId : event.recorded_at === recordedAt)
    ) {
      return index;
    }
  }
  return null;
}

function findSourceRunIndex(
  runs: JsonObject[],
  turnInstanceId: string,
  obligationId: string,
  owner: WireGoalRef | null,
): number | null {
  for (let index = 0; index < runs.length; index += 1) {
    const run = runs[index];
    if (!recordOwnedByGoalRef(run, owner)) continue;
    if (bindingText(run.turn_instance_id) !== turnInstanceId) continue;
    if (bindingText(run.ack_obligation_id) === obligationId) {
      return index;
    }
  }
  return null;
}

function expectedTodoReceiptFromOwnedQuotaEvents(
  run: JsonObject,
  quotaEvents: JsonObject[],
  params: {
    goalId: string;
    agentId: string;
    turnInstanceId: string;
    obligationId: string;
  },
): [string, string] {
  let todo = bindingText(run.todo_id) || bindingText(run.settlement_todo_id);
  let effect = bindingText(run.settlement_effect_id);
  if (todo && effect) {
    return [todo, effect];
  }
  for (const event of quotaEvents) {
    if (
      event.event_kind !== "quota_should_run" ||
      event.goal_id !== params.goalId ||
      event.agent_id !== params.agentId ||
      bindingText(event.run_id) !== params.turnInstanceId
    ) {
      continue;
    }
    const details = eventDetails(event);
    const receiptReplan = bindingText(details.replan_obligation_id);
    const retainedTodo =
      receiptReplan === params.obligationId
        ? bindingText(details.pending_action_selection_todo_id)
        : "";
    todo =
      todo ||
      bindingText(event.todo_id) ||
      bindingText(details.todo_id) ||
      retainedTodo;
    effect = effect || bindingText(details.settlement_effect_id);
  }
  return [todo, effect];
}

function writebackEventIsBound(
  event: JsonObject,
  run: JsonObject,
  events: JsonObject[],
  params: {
    goalId: string;
    agentId: string;
    obligationId: string;
    turnInstanceId: string;
    owner: WireGoalRef | null;
  },
): boolean {
  if (!recordOwnedByGoalRef(event, params.owner)) return false;
  if (
    event.event_kind !== "refresh_state" ||
    event.goal_id !== params.goalId ||
    event.agent_id !== params.agentId ||
    bindingText(event.run_id) !== params.turnInstanceId
  ) {
    return false;
  }
  const details = eventDetails(event);
  if (details.autonomous_replan_recorded !== true) return false;
  const eventObligation = bindingText(details.replan_obligation_id);
  if (eventObligation) {
    return eventObligation === params.obligationId;
  }
  const eventTodo = bindingText(event.todo_id);
  const eventEffect = bindingText(details.settlement_effect_id);
  if (!eventTodo || !eventEffect) return false;
  const ownedQuota = events.filter((entry) =>
    recordOwnedByGoalRef(entry, params.owner),
  );
  const [expectedTodo, expectedEffect] = expectedTodoReceiptFromOwnedQuotaEvents(
    run,
    ownedQuota,
    params,
  );
  return Boolean(
    expectedTodo &&
      expectedEffect &&
      eventTodo === expectedTodo &&
      eventEffect === expectedEffect,
  );
}

export function resolveWritebackOrderAttachments(rawParams: JsonObject): (JsonObject | null)[] {
  const candidateTurns = Array.isArray(rawParams.candidate_turns)
    ? rawParams.candidate_turns.map((item) => bindingText(item))
    : [];
  if (candidateTurns.length === 0) return [];

  const goalId = String(rawParams.goal_id ?? "");
  const agentId = String(rawParams.agent_id ?? "");
  const obligationId = String(rawParams.obligation_id ?? "");
  const owner = resolveOwnerGoalRef(rawParams.owner_goal_ref, goalId);
  const guardTurnId = bindingText(rawParams.guard_turn_instance_id);
  const guardStamp = bindingText(rawParams.guard_recorded_at);
  const guardEventId = bindingText(rawParams.admission_event_id) || null;

  const events = arrayOfObjects(rawParams.events);
  const ownedRuns = arrayOfObjects(rawParams.owned_runs);
  const candidateTurnSet = new Set(candidateTurns.filter((id) => id.length > 0));

  let admissionIndex: number | null = null;
  const quotaEventsByRun = new Map<string, JsonObject[]>();
  const refreshEventsByRun = new Map<string, Array<{ index: number; event: JsonObject }>>();

  for (let index = 0; index < events.length; index += 1) {
    const event = events[index];
    if (!recordOwnedByGoalRef(event, owner)) continue;
    if (event.goal_id !== goalId || event.agent_id !== agentId) continue;
    const kind = event.event_kind;
    const runIdRaw = event.run_id;
    const runIdText = bindingText(runIdRaw);
    if (kind === "quota_should_run") {
      if (
        admissionIndex === null &&
        guardTurnId &&
        (guardEventId !== null || guardStamp) &&
        runIdRaw === guardTurnId &&
        (guardEventId !== null
          ? event.event_id === guardEventId
          : event.recorded_at === guardStamp)
      ) {
        admissionIndex = index;
      }
      if (obligationId && candidateTurnSet.has(runIdText)) {
        let bucket = quotaEventsByRun.get(runIdText);
        if (!bucket) {
          bucket = [];
          quotaEventsByRun.set(runIdText, bucket);
        }
        bucket.push(event);
      }
    } else if (
      kind === "refresh_state" &&
      obligationId &&
      candidateTurnSet.has(runIdText) &&
      eventDetails(event).autonomous_replan_recorded === true
    ) {
      let bucket = refreshEventsByRun.get(runIdText);
      if (!bucket) {
        bucket = [];
        refreshEventsByRun.set(runIdText, bucket);
      }
      bucket.push({ index, event });
    }
  }

  if (!obligationId || candidateTurnSet.size === 0) {
    return candidateTurns.map(() => null);
  }

  const sourceRunsByTurn = new Map<string, JsonObject>();
  for (const run of ownedRuns) {
    const turnId = bindingText(run.turn_instance_id);
    if (!candidateTurnSet.has(turnId) || sourceRunsByTurn.has(turnId)) continue;
    if (bindingText(run.ack_obligation_id) === obligationId) {
      sourceRunsByTurn.set(turnId, run);
    }
  }

  const receiptByTurn = new Map<string, [string, string]>();
  return candidateTurns.map((turnId) => {
    if (!turnId) return null;
    const refreshRows = refreshEventsByRun.get(turnId) ?? [];
    let matched: { index: number; event: JsonObject } | null = null;
    for (const entry of refreshRows) {
      const details = eventDetails(entry.event);
      const eventObligation = bindingText(details.replan_obligation_id);
      if (eventObligation) {
        if (eventObligation === obligationId) {
          matched = entry;
          break;
        }
        continue;
      }
      const eventTodo = bindingText(entry.event.todo_id);
      const eventEffect = bindingText(details.settlement_effect_id);
      if (!eventTodo || !eventEffect) continue;
      let expected = receiptByTurn.get(turnId);
      if (expected === undefined) {
        expected = expectedTodoReceiptFromOwnedQuotaEvents(
          sourceRunsByTurn.get(turnId) ?? {},
          quotaEventsByRun.get(turnId) ?? [],
          { goalId, agentId, turnInstanceId: turnId, obligationId },
        );
        receiptByTurn.set(turnId, expected);
      }
      if (
        expected[0] &&
        expected[1] &&
        eventTodo === expected[0] &&
        eventEffect === expected[1]
      ) {
        matched = entry;
        break;
      }
    }
    if (matched === null) return null;
    return {
      writeback_recorded_at: matched.event.recorded_at ?? null,
      writeback_goal_id: matched.event.goal_id ?? null,
      writeback_agent_id: matched.event.agent_id ?? null,
      writeback_turn_instance_id: matched.event.run_id ?? null,
      writeback_obligation_id: obligationId,
      writeback_follows_admission:
        admissionIndex !== null && matched.index > admissionIndex,
    };
  });
}

export function evaluateAutonomousReplanAckHistoryPolicy(
  rawRequest: unknown,
): JsonObject {
  const request = requireJsonObject(
    rawRequest,
    "work_item.autonomous_replan_ack_history.project params",
  );
  if (request.schema_version !== AUTONOMOUS_REPLAN_ACK_HISTORY_REQUEST_SCHEMA) {
    throw new EffectRuntimeRequestError(
      "Autonomous replan ACK history policy request schema mismatch",
    );
  }
  const operation = requireStringLiteral(
    request.operation,
    POLICY_OPERATIONS,
    "operation",
    "unsupported autonomous replan ACK history operation",
  );
  if (operation === "drop_unowned") {
    if (!Array.isArray(request.runs)) {
      throw new EffectRuntimeRequestError("runs must be an array");
    }
    const runs = request.runs.map((entry, idx) =>
      requireJsonObject(entry, `runs[${idx}]`),
    );
    const result = dropUnownedRecordedReplanAcks(
      runs,
      String(request.goal_id ?? ""),
      request.goal_ref,
    );
    return {
      schema_version: AUTONOMOUS_REPLAN_ACK_HISTORY_RESULT_SCHEMA,
      operation,
      ...result,
    };
  }
  if (operation === "attach_writeback_order") {
    return {
      schema_version: AUTONOMOUS_REPLAN_ACK_HISTORY_RESULT_SCHEMA,
      operation,
      attachments: resolveWritebackOrderAttachments(request),
    };
  }
  const goalId = String(request.goal_id ?? "");
  const owner = resolveOwnerGoalRef(request.owner_goal_ref, goalId);
  if (operation === "admission_event_index") {
    return {
      schema_version: AUTONOMOUS_REPLAN_ACK_HISTORY_RESULT_SCHEMA,
      operation,
      index: findAdmissionEventIndex(arrayOfObjects(request.events), {
        goalId,
        agentId: String(request.agent_id ?? ""),
        turnInstanceId: String(request.turn_instance_id ?? ""),
        recordedAt: String(request.recorded_at ?? ""),
        owner,
        eventId:
          typeof request.event_id === "string" && request.event_id.length > 0
            ? request.event_id
            : null,
      }),
    };
  }
  if (operation === "source_run_index") {
    return {
      schema_version: AUTONOMOUS_REPLAN_ACK_HISTORY_RESULT_SCHEMA,
      operation,
      index: findSourceRunIndex(
        arrayOfObjects(request.runs),
        String(request.turn_instance_id ?? ""),
        String(request.obligation_id ?? ""),
        owner,
      ),
    };
  }
  if (operation === "expected_todo_receipt") {
    const ownedQuota = arrayOfObjects(request.events).filter((entry) =>
      recordOwnedByGoalRef(entry, owner),
    );
    const [todo, effect] = expectedTodoReceiptFromOwnedQuotaEvents(
      isPlainObject(request.run) ? request.run : {},
      ownedQuota,
      {
        goalId,
        agentId: String(request.agent_id ?? ""),
        turnInstanceId: String(request.turn_instance_id ?? ""),
        obligationId: String(request.obligation_id ?? ""),
      },
    );
    return {
      schema_version: AUTONOMOUS_REPLAN_ACK_HISTORY_RESULT_SCHEMA,
      operation,
      todo_id: todo,
      effect_id: effect,
    };
  }
  if (operation === "writeback_event_is_bound") {
    return {
      schema_version: AUTONOMOUS_REPLAN_ACK_HISTORY_RESULT_SCHEMA,
      operation,
      bound: writebackEventIsBound(
        requireJsonObject(request.event, "event"),
        isPlainObject(request.run) ? request.run : {},
        arrayOfObjects(request.events),
        {
          goalId,
          agentId: String(request.agent_id ?? ""),
          obligationId: String(request.obligation_id ?? ""),
          turnInstanceId: String(request.turn_instance_id ?? ""),
          owner,
        },
      ),
    };
  }
  const turnInstanceId = String(request.turn_instance_id ?? "");
  const obligationId = String(request.obligation_id ?? "");
  const runs = arrayOfObjects(request.runs);
  const events = arrayOfObjects(request.events);
  let matchedIndex: number | null = null;
  if (turnInstanceId && obligationId) {
    const runIdx = findSourceRunIndex(runs, turnInstanceId, obligationId, owner);
    const run = runIdx !== null ? runs[runIdx] : {};
    for (let idx = 0; idx < events.length; idx += 1) {
      if (
        writebackEventIsBound(events[idx], run, events, {
          goalId,
          agentId: String(request.agent_id ?? ""),
          obligationId,
          turnInstanceId,
          owner,
        })
      ) {
        matchedIndex = idx;
        break;
      }
    }
  }
  return {
    schema_version: AUTONOMOUS_REPLAN_ACK_HISTORY_RESULT_SCHEMA,
    operation,
    index: matchedIndex,
  };
}
