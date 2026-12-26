import type {JsonObject} from "../../control_plane/effect_program.ts";
import {EffectRuntimeRequestError} from "../../control_plane/effect_runtime_errors.ts";
import {requireJsonObject} from "../../control_plane/runtime_decode.ts";

function isPrimaryTurnReply(row: JsonObject, turnId: string): boolean {
  return (row.role === "agent" || row.role === "error") &&
    row.origin !== "manager_followup" &&
    row.message_id !== `settled.${turnId}`;
}

/**
 * Restore turn execution order for legacy interleaved ``messages.jsonl`` logs.
 *
 * Older Cores appended queued ``user(T2)`` rows before ``T1`` emitted its
 * reply. When a Turn's first ``user`` row precedes an earlier Turn's first
 * primary ``agent``/``error`` reply, defer that premature ``user`` row until
 * immediately after the blocking Turn's contiguous primary reply without
 * crossing the deferred Turn's own primary reply.
 *
 * Mid-turn steered inputs, non-turn messages, ``manager_followup`` returns,
 * and ``settled.<turn_id>`` summaries keep their original positions. Clean
 * transcripts return ``{changed: false}`` so callers keep cached digests.
 */
export function orderLegacyQueuedMessages(input: JsonObject): JsonObject {
  if (!Array.isArray(input.rows)) {
    throw new EffectRuntimeRequestError("rows must be an array");
  }
  const rows = input.rows.map(value => requireJsonObject(value, "history row"));
  const firstUserIdx = new Map<string, number>();
  const firstReplyIdx = new Map<string, number>();
  let openTurns = 0;
  let hasOverlap = false;

  for (let index = 0; index < rows.length; index += 1) {
    const row = rows[index];
    const turnId = row.turn_id;
    if (typeof turnId !== "string" || !turnId) continue;
    if (row.role === "user") {
      if (!firstUserIdx.has(turnId)) {
        if (openTurns > 0) hasOverlap = true;
        firstUserIdx.set(turnId, index);
        if (!firstReplyIdx.has(turnId)) openTurns += 1;
      }
    } else if (isPrimaryTurnReply(row, turnId) && !firstReplyIdx.has(turnId)) {
      firstReplyIdx.set(turnId, index);
      if (firstUserIdx.has(turnId)) openTurns -= 1;
    }
  }
  if (!hasOverlap) {
    return {changed: false};
  }

  const openReplies = new Map<string, number>();
  const deferredAfter = new Map<number, number[]>();
  const deferredIndices = new Set<number>();

  for (let index = 0; index < rows.length; index += 1) {
    const row = rows[index];
    const turnId = row.turn_id;
    if (typeof turnId !== "string" || !turnId) continue;
    if (row.role === "user" && firstUserIdx.get(turnId) === index) {
      const replyIdx = firstReplyIdx.get(turnId);
      let anchor = -1;
      for (const candidate of openReplies.values()) {
        if ((replyIdx === undefined || candidate < replyIdx) && candidate > anchor) {
          anchor = candidate;
        }
      }
      if (anchor >= 0) {
        const anchorTurnId = rows[anchor].turn_id;
        while (
          typeof anchorTurnId === "string" &&
          anchor + 1 < rows.length &&
          (replyIdx === undefined || anchor + 1 < replyIdx) &&
          rows[anchor + 1].turn_id === anchorTurnId &&
          isPrimaryTurnReply(rows[anchor + 1], anchorTurnId)
        ) {
          anchor += 1;
        }
        const pending = deferredAfter.get(anchor);
        if (pending) pending.push(index);
        else deferredAfter.set(anchor, [index]);
        deferredIndices.add(index);
      }
      if (replyIdx !== undefined && replyIdx > index) {
        openReplies.set(turnId, replyIdx);
      }
    } else if (firstReplyIdx.get(turnId) === index) {
      openReplies.delete(turnId);
    }
  }

  if (deferredIndices.size === 0) {
    return {changed: false};
  }
  const order: number[] = [];
  for (let index = 0; index < rows.length; index += 1) {
    if (deferredIndices.has(index)) continue;
    order.push(index);
    const pending = deferredAfter.get(index);
    if (pending) order.push(...pending);
  }
  return {changed: true, order};
}

/**
 * Decide whether an explicit single-turn ``?turn_id=`` read synthesizes a
 * pending user message while a deferred queued Turn has not entered
 * ``messages.jsonl``. Accepts compact eligibility flags so large image
 * payloads never traverse inline IPC.
 */
export function projectPendingQueuedUserMessage(input: JsonObject): JsonObject {
  const turnId = input.turn_id;
  if (typeof turnId !== "string" || !turnId || input.status !== "queued") {
    return {emit: false};
  }
  if (input.has_acceptance === true) {
    return {emit: false};
  }
  if (input.queue_mutation_action === "cancel") {
    return {emit: false};
  }
  if (input.has_user_row === true) {
    return {emit: false};
  }
  if (input.attachments_valid === false) {
    return {emit: false};
  }
  return {
    emit: true,
    message_id: `queue.${turnId}`,
    include_origin: typeof input.origin === "string" && input.origin.length > 0,
    include_attachments: input.attachments_valid_nonempty === true,
    include_uploads: input.uploads_valid_nonempty === true,
    queue_input_revision:
      Number.isSafeInteger(input.input_revision) && Number(input.input_revision) > 0
        ? input.input_revision
        : null,
  };
}
