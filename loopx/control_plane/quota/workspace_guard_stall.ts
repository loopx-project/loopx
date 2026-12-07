import type {JsonObject} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {parseWireExactGoalRef} from "../goals/acceptance_lifecycle.ts";
import {
  committedGoalRolloutEvents,
  HEARTBEAT_RECEIPT_EVENT_KIND,
  readGoalRolloutEventSnapshot,
  receiptMatchesGoalRef,
} from "../rollout_receipt_log.ts";
import {
  jsonObject,
  optionalNonEmptyString,
  requireInteger,
  requireJsonObject,
  requireNonEmptyString,
} from "../runtime_decode.ts";
import {EffectiveAction} from "./effective_action.generated.ts";

export const WORKSPACE_GUARD_STALL_SCHEMA_VERSION = "workspace_guard_stall_v0";
export const DEFAULT_WORKSPACE_GUARD_BOUNCE_THRESHOLD = 2;

const PROGRESS_BREAK_EVENT_KINDS: ReadonlySet<string> = new Set([
  "quota_spend",
  "refresh_state",
  "todo_complete",
  "todo_update",
  "todo_create",
  "todo_supersede",
  "todo_archive",
  "autonomous_replan_ack",
]);

function trimmedString(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  return trimmed.length > 0 ? trimmed : null;
}

function eventTodoId(event: JsonObject): string | null {
  const details = jsonObject(event.details);
  return (
    trimmedString(event.todo_id) ??
    trimmedString(details?.selected_todo_id) ??
    trimmedString(details?.todo_id)
  );
}

export interface WorkspaceGuardStallInput {
  readonly goalId: string;
  readonly agentId: string;
  readonly todoId: string | null;
  readonly currentTurnInstanceId: string | null;
  readonly goalRef: JsonObject | null;
  readonly threshold: number;
  readonly events: readonly JsonObject[];
}

/**
 * Pure detector for consecutive unrecovered `agent_workspace_repair` bounces
 * on one `(goal_id, agent_id, todo_id)` lane without intervening progress.
 *
 * A single first-time bounce stays below the default threshold (`2`) so normal
 * workspace relocation prompts remain untouched. Once `>= threshold` distinct
 * consecutive bounce turns accumulate without progress, the detector emits a
 * structured `workspace_guard_stall_v0` signal so the caller can escalate to
 * zero-repo-edit control-plane replanning instead of repeating
 * `stall_observation: "not_applicable"` forever.
 */
export function detectWorkspaceGuardStallFromEvents(
  input: WorkspaceGuardStallInput,
): JsonObject {
  const {goalId, agentId, todoId, currentTurnInstanceId, goalRef, threshold, events} = input;
  const seenBounceTurns = new Set<string>();
  const bounceTurnIds: string[] = [];
  let latestBounceAt: string | null = null;
  let observedTodoId: string | null = todoId;

  for (let index = events.length - 1; index >= 0; index -= 1) {
    const event = events[index];
    if (event.goal_id !== goalId) continue;
    if (event.agent_id !== agentId) continue;
    if (!receiptMatchesGoalRef(event, goalRef)) continue;

    const runId = trimmedString(event.run_id);
    if (currentTurnInstanceId !== null && runId === currentTurnInstanceId) {
      continue;
    }

    const kind = trimmedString(event.event_kind);
    if (kind === null) continue;
    if (PROGRESS_BREAK_EVENT_KINDS.has(kind)) {
      break;
    }
    if (kind !== HEARTBEAT_RECEIPT_EVENT_KIND) {
      continue;
    }

    const status = trimmedString(event.status);
    if (status !== EffectiveAction.AGENT_WORKSPACE_REPAIR) {
      break;
    }

    const candidateTodoId = eventTodoId(event);
    if (observedTodoId !== null && candidateTodoId !== null && candidateTodoId !== observedTodoId) {
      break;
    }
    if (observedTodoId === null && candidateTodoId !== null) {
      observedTodoId = candidateTodoId;
    }

    const turnKey = runId ?? trimmedString(event.event_id) ?? `event:${index}`;
    if (!seenBounceTurns.has(turnKey)) {
      seenBounceTurns.add(turnKey);
      if (runId !== null && bounceTurnIds.length < 5) {
        bounceTurnIds.push(runId);
      }
      if (latestBounceAt === null) {
        latestBounceAt = trimmedString(event.recorded_at);
      }
    }
  }

  const consecutiveBounces = seenBounceTurns.size;
  const detected = consecutiveBounces >= threshold;
  const stallObservation = detected
    ? "workspace_guard_stall_escalated"
    : consecutiveBounces > 0
      ? "workspace_guard_bounce_observed"
      : "not_applicable";
  const targetLabel = observedTodoId ?? "the current lane";

  return {
    schema_version: WORKSPACE_GUARD_STALL_SCHEMA_VERSION,
    detected,
    goal_id: goalId,
    agent_id: agentId,
    todo_id: observedTodoId,
    consecutive_bounces: consecutiveBounces,
    threshold,
    bounce_turn_ids: bounceTurnIds,
    latest_bounce_at: latestBounceAt,
    stall_observation: stallObservation,
    reason: detected
      ? `workspace_guard blocked ${consecutiveBounces} consecutive turns without progress on ${targetLabel}; escalate to autonomous replan without repository edits`
      : null,
  };
}

/**
 * Runtime handler for `"quota.workspace_guard_stall.evaluate"`.
 * Reads committed events from the Goal rollout-event log unless pure `events`
 * are supplied directly for deterministic unit testing.
 */
export async function evaluateWorkspaceGuardStall(
  value: unknown,
): Promise<JsonObject> {
  const params = requireJsonObject(value, "quota.workspace_guard_stall params");
  const goalId = requireNonEmptyString(params.goal_id, "goal_id").trim();
  const agentId = requireNonEmptyString(params.agent_id, "agent_id").trim();
  const todoId = optionalNonEmptyString(params.todo_id, "todo_id");
  const currentTurnInstanceId = optionalNonEmptyString(
    params.current_turn_instance_id,
    "current_turn_instance_id",
  );
  const goalRef = params.goal_ref == null
    ? null
    : parseWireExactGoalRef(params.goal_ref, "goal_ref");
  const threshold = params.threshold === undefined
    ? DEFAULT_WORKSPACE_GUARD_BOUNCE_THRESHOLD
    : requireInteger(params.threshold, "threshold");
  if (threshold < 1) {
    throw new EffectRuntimeRequestError("threshold must be a positive integer");
  }

  let events: readonly JsonObject[];
  if (params.events !== undefined) {
    if (!Array.isArray(params.events)) {
      throw new EffectRuntimeRequestError("events must be an array");
    }
    events = params.events.map((row, index) =>
      requireJsonObject(row, `events[${index}]`),
    );
  } else {
    const runtimeRoot = optionalNonEmptyString(params.runtime_root, "runtime_root");
    if (runtimeRoot === null) {
      events = [];
    } else {
      const snapshot = await readGoalRolloutEventSnapshot(runtimeRoot, goalId);
      events = committedGoalRolloutEvents(snapshot);
    }
  }

  return detectWorkspaceGuardStallFromEvents({
    goalId,
    agentId,
    todoId,
    currentTurnInstanceId,
    goalRef,
    threshold,
    events,
  });
}
