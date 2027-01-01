/**
 * Read-only Codex App rollout observer for user-initiated Stop interrupts.
 *
 * Host rollout records are provider observations, never execution grants.
 * When a user clicks Stop in Codex App, Codex closes the interrupted turn with
 * an `event_msg` carrying `type: "turn_aborted"` and `reason: "interrupted"`.
 * If the installed heartbeat automation remains ACTIVE and immediately fires a
 * scheduled wake on the same thread before any manual user turn or normal turn
 * completion, this observer reports `status: "interrupted"` so quota can issue
 * `stop_until_explicit_resume` instead of resuming the interrupted work.
 *
 * Message content, local paths, and thread identifiers are never returned.
 */
import {observeCodexRollout} from "./codex_rollout.ts";

export type CodexHeartbeatInterruptObservation =
  | {
    status: "interrupted";
    reason: "preceding_turn_user_interrupted";
    abort_reason: "interrupted";
    aborted_at: string | null;
    current_turn_trigger: string;
  }
  | {
    status: "not_interrupted";
    reason: string;
  }
  | {
    status: "unavailable";
    reason: string;
  };

const unavailable = (reason: string): CodexHeartbeatInterruptObservation => ({
  status: "unavailable",
  reason,
});

const notInterrupted = (reason: string): CodexHeartbeatInterruptObservation => ({
  status: "not_interrupted",
  reason,
});

const isRecord = (value: unknown): value is Record<string, unknown> =>
  value !== null && typeof value === "object" && !Array.isArray(value);

function scheduledHeartbeatTrigger(payload: Record<string, unknown>): string | null {
  const attribution = payload.turn_attribution;
  if (!isRecord(attribution)) return null;
  const trigger = attribution.turn_trigger;
  if (trigger !== "automation_heartbeat" && trigger !== "automation_heartbeat_scheduled") {
    return null;
  }
  if (attribution.parent_turn_id !== undefined && attribution.parent_turn_id !== null) {
    return null;
  }
  const attrTurnId = attribution.turn_id;
  const startedTurnId = payload.turn_id;
  if (
    typeof attrTurnId === "string" && attrTurnId
    && typeof startedTurnId === "string" && startedTurnId
    && startedTurnId !== attrTurnId
  ) {
    return null;
  }
  const expectedTransport: readonly [string, string][] = [
    ["payload_kind", "heartbeat_xml"],
    ["delivery_kind", "user_input"],
    ["message_role", "user"],
  ];
  for (const [field, expected] of expectedTransport) {
    const observed = attribution[field] ?? payload[field];
    if (observed !== undefined && observed !== null && observed !== expected) {
      return null;
    }
  }
  return trigger;
}

/**
 * Classify complete JSONL lines from a Codex rollout tail in chronological order.
 *
 * Walks backward from the newest record:
 * 1. Confirms there is an open current turn whose `task_started` is attributed
 *    by the host to a scheduled heartbeat automation wake.
 * 2. Inspects the immediately preceding turn boundary: only an explicit
 *    `turn_aborted` with `reason: "interrupted"` (and no intervening user turn,
 *    user message, or normal completion) reports `status: "interrupted"`.
 */
export function classifyCodexHeartbeatInterruptLines(
  lines: readonly string[],
): CodexHeartbeatInterruptObservation {
  let currentTurnTrigger: string | null = null;
  for (let index = lines.length - 1; index >= 0; index -= 1) {
    const line = lines[index] ?? "";
    if (!line.trim()) continue;
    let record: unknown;
    try {
      record = JSON.parse(line);
    } catch {
      return unavailable("malformed_record");
    }
    if (!isRecord(record) || !isRecord(record.payload)) {
      return unavailable("malformed_record");
    }
    const payload = record.payload;
    if (currentTurnTrigger === null) {
      if (record.type !== "event_msg") continue;
      const kind = payload.type;
      if (kind === "task_complete" || kind === "task_completed" || kind === "turn_aborted") {
        return notInterrupted("no_active_turn");
      }
      if (kind !== "task_started") continue;
      const trigger = scheduledHeartbeatTrigger(payload);
      if (trigger === null) {
        return notInterrupted("current_turn_not_scheduled_heartbeat");
      }
      currentTurnTrigger = trigger;
      continue;
    }
    if (record.type === "response_item" && payload.type === "message" && payload.role === "user") {
      return notInterrupted("user_input_observed_after_prior_turn");
    }
    if (record.type !== "event_msg") continue;
    const kind = payload.type;
    if (kind === "user_message") {
      return notInterrupted("user_input_observed_after_prior_turn");
    }
    if (kind === "turn_aborted") {
      if (payload.reason !== "interrupted") {
        return notInterrupted("prior_turn_abort_not_user_interrupted");
      }
      return {
        status: "interrupted",
        reason: "preceding_turn_user_interrupted",
        abort_reason: "interrupted",
        aborted_at: typeof record.timestamp === "string" && record.timestamp ? record.timestamp : null,
        current_turn_trigger: currentTurnTrigger,
      };
    }
    if (kind === "task_complete" || kind === "task_completed") {
      return notInterrupted("preceding_turn_completed");
    }
    if (kind === "task_started") {
      return notInterrupted("preceding_turn_not_aborted");
    }
  }
  return currentTurnTrigger === null
    ? unavailable("active_turn_start_not_in_tail")
    : notInterrupted("no_preceding_turn_in_tail");
}

/**
 * Inspect one bound Codex thread rollout read-only within its home boundary.
 */
export async function readCodexHeartbeatInterruptObservation(
  params: Record<string, unknown>,
): Promise<CodexHeartbeatInterruptObservation> {
  return observeCodexRollout(params, classifyCodexHeartbeatInterruptLines);
}
