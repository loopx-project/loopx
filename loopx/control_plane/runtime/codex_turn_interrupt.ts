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
import {open, realpath} from "node:fs/promises";
import {isAbsolute, relative} from "node:path";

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

const INITIAL_HEADER_BYTES = 16 * 1024;
const MAX_HEADER_BYTES = 2 * 1024 * 1024;
const MAX_TAIL_BYTES = 8 * 1024 * 1024;
const TAIL_WINDOW_STEPS: readonly number[] = [256 * 1024, 1024 * 1024, MAX_TAIL_BYTES];

function needsLargerTailWindow(observation: CodexHeartbeatInterruptObservation): boolean {
  return (
    (observation.status === "unavailable" && observation.reason === "active_turn_start_not_in_tail")
    || (observation.status === "not_interrupted" && observation.reason === "no_preceding_turn_in_tail")
  );
}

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
  const {home, path, thread_id: thread} = params;
  if (typeof home !== "string" || typeof path !== "string" || typeof thread !== "string" || !thread) {
    return unavailable("session_not_bound");
  }
  try {
    const root = await realpath(home);
    const source = await realpath(path);
    const child = relative(root, source);
    if (
      !child
      || child === ".."
      || child.startsWith(`..${process.platform === "win32" ? "\\" : "/"}`)
      || isAbsolute(child)
    ) {
      return unavailable("source_outside_home");
    }
    const file = await open(source, "r");
    try {
      const start = await file.stat();
      let headerLimit = Math.min(start.size, INITIAL_HEADER_BYTES);
      let header = Buffer.alloc(headerLimit);
      let read = await file.read(header, 0, header.length, 0);
      let opening = header.subarray(0, read.bytesRead);
      let lf = opening.indexOf(10);
      if (lf < 0 && start.size > headerLimit) {
        headerLimit = Math.min(start.size, MAX_HEADER_BYTES);
        header = Buffer.alloc(headerLimit);
        read = await file.read(header, 0, header.length, 0);
        opening = header.subarray(0, read.bytesRead);
        lf = opening.indexOf(10);
      }
      if (lf < 0) return unavailable("session_header_incomplete_or_oversized");
      const meta: unknown = JSON.parse(opening.subarray(0, lf).toString("utf8"));
      if (
        !isRecord(meta)
        || meta.type !== "session_meta"
        || !isRecord(meta.payload)
        || (meta.payload.id ?? meta.payload.session_id) !== thread
      ) {
        return unavailable("session_identity_mismatch");
      }
      let observation: CodexHeartbeatInterruptObservation = unavailable("active_turn_start_not_in_tail");
      for (const windowBytes of TAIL_WINDOW_STEPS) {
        const offset = Math.max(0, start.size - windowBytes);
        const tail = Buffer.alloc(start.size - offset);
        const count = await file.read(tail, 0, tail.length, offset);
        if (count.bytesRead !== tail.length) return unavailable("source_changed_during_read");
        const lines = tail.toString("utf8").split("\n");
        // Discard an empty trailing element after the final newline, or a line
        // currently being appended by the host without a newline yet.
        lines.pop();
        if (offset > 0) lines.shift();
        observation = classifyCodexHeartbeatInterruptLines(lines);
        if (offset === 0 || !needsLargerTailWindow(observation)) {
          break;
        }
      }
      const end = await file.stat();
      if (end.ino !== start.ino || end.size < start.size) {
        return unavailable("source_changed_during_read");
      }
      return observation;
    } finally {
      await file.close();
    }
  } catch {
    return unavailable("host_record_unavailable");
  }
}
