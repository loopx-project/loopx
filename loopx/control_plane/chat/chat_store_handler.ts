import type { JsonObject } from "../effect_program.ts";
import { requireJsonObject, requireNonEmptyString } from "../runtime_decode.ts";
import {
  appendCompletedResponseEvents,
  appendEventsBatch,
  compactCompletedEvents,
  compactRowsHandler,
  listCompletingTurns,
} from "./chat_event_store.ts";
import {
  completeRecoveredTerminalization,
  createQueuedTurn,
  failUnrecoverableQueuedTurn,
  mutateQueuedInput,
  queuedTurns,
  recoverQueuedTurnInput,
  settleExpiredQueuedTurns,
  writeQueueSteering,
} from "./chat_ingress_queue_store.ts";
import {
  createIngressReceipt,
  hasDeliveredLiveSteer,
  loopxIngress,
  strictIngressReceipt,
  updateIngressReceipt,
} from "./chat_ingress_receipts_store.ts";
import {
  beginTurnInterrupt,
  completeAttachedTurn,
  finalizeAttachedTurnCompletion,
  finalizeManagedTurnCompletion,
  loadTurn,
  previousReplyTurns,
  retainNativeResult,
  updateTurn,
} from "./chat_turn_store.ts";
import { throwChatValueError } from "./chat_store_io.ts";

type ChatStoreOp = (params: JsonObject) => Promise<JsonObject>;

const CHAT_STORE_OPS: Readonly<Record<string, ChatStoreOp>> = {
  "queue.list": queuedTurns,
  "queue.create": createQueuedTurn,
  "queue.mutate": mutateQueuedInput,
  "queue.write_steering": writeQueueSteering,
  "queue.complete_recovered_terminalization": completeRecoveredTerminalization,
  "queue.recover_input": recoverQueuedTurnInput,
  "queue.settle_expired": settleExpiredQueuedTurns,
  "queue.fail_unrecoverable": failUnrecoverableQueuedTurn,
  "receipt.strict": strictIngressReceipt,
  "receipt.create": createIngressReceipt,
  "receipt.update": updateIngressReceipt,
  "receipt.loopx": loopxIngress,
  "receipt.has_delivered_live_steer": hasDeliveredLiveSteer,
  "turn.load": loadTurn,
  "turn.previous_replies": previousReplyTurns,
  "turn.retain_native_result": retainNativeResult,
  "turn.update": updateTurn,
  "turn.begin_interrupt": beginTurnInterrupt,
  "turn.finalize_managed_completion": finalizeManagedTurnCompletion,
  "turn.finalize_attached_completion": finalizeAttachedTurnCompletion,
  "turn.complete_attached": completeAttachedTurn,
  "event.append_completed_response": appendCompletedResponseEvents,
  "event.append_batch": appendEventsBatch,
  "event.compact_completed": compactCompletedEvents,
  "event.compact_rows": compactRowsHandler,
  "event.list_completing": listCompletingTurns,
};

const OPS_WITHOUT_SESSION_ID = new Set([
  "event.compact_completed",
  "event.compact_rows",
  "event.list_completing",
  "receipt.has_delivered_live_steer",
]);

const OPS_WITH_TURN_ID = new Set([
  "queue.mutate",
  "queue.complete_recovered_terminalization",
  "queue.fail_unrecoverable",
  "turn.load",
  "turn.retain_native_result",
  "turn.update",
  "turn.begin_interrupt",
  "turn.finalize_managed_completion",
  "turn.finalize_attached_completion",
  "turn.complete_attached",
  "event.append_completed_response",
  "event.append_batch",
]);

export async function transactChatStore(rawParams: JsonObject): Promise<JsonObject> {
  const params = requireJsonObject(rawParams, "chat.store.transact params");
  const op = requireNonEmptyString(params.op, "chat.store.transact op");
  const handler = Object.hasOwn(CHAT_STORE_OPS, op) ? CHAT_STORE_OPS[op] : undefined;
  if (!handler) {
    throwChatValueError(`unsupported chat.store.transact op: ${op}`);
  }
  requireNonEmptyString(params.runtime_root, `${op} runtime_root`);
  if (!OPS_WITHOUT_SESSION_ID.has(op)) {
    requireNonEmptyString(params.session_id, `${op} session_id`);
  }
  if (OPS_WITH_TURN_ID.has(op)) {
    requireNonEmptyString(params.turn_id, `${op} turn_id`);
  }
  return await handler(params);
}
