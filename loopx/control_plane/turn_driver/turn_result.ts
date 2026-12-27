/** Read-only Turn result checks shared by controller admission and history.
 * Qualifying a result pair alone grants no lineage, progress or dispatch authority. */
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { jsonObject, type JsonObject } from "../runtime_decode.ts";
import { TURN_RESULT_KINDS, type LoopXTurnResultKindValue } from "./turn_contract_generated.ts";

const object = (value: unknown): JsonObject => jsonObject(value) ?? {};
type Text = (value: unknown) => string;
const wireText: Text = value => typeof value === "string" ? value : "";

export class ControllerTypeError extends EffectRuntimeRequestError {}
export function requireThat(condition: unknown, message: string): asserts condition {
  if (!condition) throw new EffectRuntimeRequestError(message);
}

export function isValidatedWork(kind: unknown): kind is "validated_progress" | "validated_completion" {
  return kind === "validated_progress" || kind === "validated_completion";
}

export function qualifyTurnResult(execution: JsonObject, repr: Text = wireText) {
  requireThat(execution.schema_version === "loopx_turn_execution_v0",
    "validated turn receipt requires schema_version=loopx_turn_execution_v0");
  const receipt = object(execution.receipt);
  requireThat(receipt.schema_version === "loopx_turn_receipt_validation_v0",
    "validated turn receipt requires schema_version=loopx_turn_receipt_validation_v0");
  requireThat(receipt.ok === true, "validated turn receipt requires ok=true");
  const kind = receipt.result_kind;
  requireThat((TURN_RESULT_KINDS as readonly unknown[]).includes(kind),
    `validated turn receipt has unsupported result_kind ${repr(receipt.result_kind)}`);
  requireThat(execution.result_kind === kind, "execution result_kind does not match its receipt");
  const material = isValidatedWork(kind)
    || (kind === "replan_required" && (receipt.status === "committed" || execution.status === "committed"));
  requireThat(!material || receipt.status === "committed" && execution.status === "committed",
    `material result ${kind} requires a fully committed Turn execution and receipt`);
  return {kind: kind as LoopXTurnResultKindValue, receipt, material};
}

function settlementEffect(execution: JsonObject, expectedEffect: string | null, text: Text, spend: boolean): string {
  const settlement = object(execution.settlement_result);
  requireThat(settlement.ok === true && settlement.failure == null,
    "material Turn execution requires a successful settlement");
  if (!Array.isArray(settlement.receipts))
    throw new ControllerTypeError("material Turn execution is missing settlement receipts");
  const receipts = settlement.receipts.map(object);
  const steps = ["validation", "durable_writeback"];
  if (spend) steps.push("quota_spend");
  requireThat(receipts.length === steps.length && receipts.every((row, i) => text(row.step_kind) === steps[i]),
  "material Turn execution requires ordered validation/writeback/spend receipts");
  const ids = new Set(receipts.map(item => text(item.effect_id)));
  requireThat(!ids.has("") && ids.size === 1,
    "material Turn settlement receipts must share one effect identity");
  const effect = [...ids][0];
  requireThat(expectedEffect && expectedEffect === effect,
    "material Turn settlement identity does not match the transaction receipt");
  requireThat(receipts.every(item => item.status === "committed"),
    "material Turn settlement receipts must be committed");
  return effect;
}

/** Replays retain the original slot count even when they perform no new debit. */
export function isUnspentAttempt(execution: JsonObject): boolean {
  return (execution.result_kind === "replan_required" || execution.result_kind === "validated_progress")
    && execution.quota_slot_spend_count === 0;
}

/** A blocked writeback closes the attempt without qualifying it as paid work. */
function blockedEffect(execution: JsonObject, expected: string | null, text: Text): string | null {
  const receipt = object(execution.receipt);
  if (receipt.closeout_kind !== "typed_blocked_writeback_no_spend") return null;
  const eligibility = object(receipt.commit_eligibility), effects = object(execution.effects);
  const replay = execution.replayed === true && effects.host_invoked === false && effects.state_written === false;
  const original = execution.replayed === false && effects.state_written === true;
  requireThat(isUnspentAttempt(execution)
    && execution.status === "committed" && execution.dry_run === false && (original || replay)
    && expected === wireText(receipt.settlement_effect_id)
    && eligibility.writeback === true && eligibility.quota_spend === false && eligibility.scheduler_ack === true
    && effects.quota_spent === false && !Object.hasOwn(execution, "host_failure"),
  "material Turn execution requires ordered validation/writeback/spend receipts consistent with zero spend");
  return settlementEffect(execution, expected, text, false);
}

export function blockedNoSpendWriteback(execution: JsonObject): boolean {
  try {
    return blockedEffect(execution, wireText(object(execution.receipt).settlement_effect_id), wireText) !== null;
  } catch (error) {
    if (error instanceof EffectRuntimeRequestError) return false;
    throw error;
  }
}

export function materialEffect(execution: JsonObject, expectedEffect: string | null, text: Text = wireText): string {
  const blocked = blockedEffect(execution, expectedEffect, text);
  const effect = blocked ?? settlementEffect(execution, expectedEffect, text, true);
  const effects = object(execution.effects);
  const replay = execution.replayed === true && execution.dry_run === false
    && execution.status === "committed"
    // Retain the historical Python numeric equality for this v0 replay marker.
    && (execution.quota_slot_spend_count === 1 || execution.quota_slot_spend_count === true)
    && effects.host_invoked === false && effects.state_written === false && effects.quota_spent === false;
  requireThat(blocked !== null || replay || effects.state_written === true && effects.quota_spent === true,
    "material Turn execution is missing durable effect evidence");
  requireThat(object(execution.scheduler).completed === true,
    "material Turn execution is missing completed scheduler handoff");
  return effect;
}

export function completionOutcome(value: unknown, expectedTodo: string, text: Text = wireText): JsonObject {
  if (!jsonObject(value)) throw new ControllerTypeError("validated completion is missing its durable Todo outcome");
  const completion = object(value);
  const todo = text(completion.todo_id);
  requireThat(expectedTodo && todo === expectedTodo, "validated completion is missing its durable Todo outcome");
  const continuation = text(completion.continuation);
  requireThat(["successor", "active_goal", "no_followup"].includes(continuation),
    "validated completion has an invalid continuation outcome");
  const outcome: JsonObject = {todo_id: todo, continuation};
  if (continuation === "successor") {
    const successors = completion.successor_todo_ids;
    requireThat(Array.isArray(successors) && successors.length
      && successors.every(item => typeof item === "string" && item),
    "successor completion requires successor Todo ids");
    outcome.successor_todo_ids = [...successors];
  }
  return outcome;
}

/** A native transcript can contain decisions without a Todo. Only validated
 * work claims need the bound Todo and the complete material effect chain here. */
export function historyTurnResult(execution: JsonObject, goal: string, agent?: string): LoopXTurnResultKindValue | null {
  try {
    const {kind, receipt} = qualifyTurnResult(execution);
    const identity = object(receipt.lineage);
    if (identity.goal_id !== goal || !wireText(identity.agent_id) || (agent && identity.agent_id !== agent)
      || !wireText(receipt.turn_key) || receipt.turn_key !== execution.resume_turn_key) return null;
    if (!isValidatedWork(kind)) return kind;
    const todo = wireText(identity.todo_id);
    if (execution.ok !== true || execution.dry_run === true || object(execution.validation).ok !== true
      || !todo || isUnspentAttempt(execution) || Object.hasOwn(execution, "host_failure")) return null;
    materialEffect(execution, wireText(receipt.settlement_effect_id));
    if (kind === "validated_completion") completionOutcome(execution.todo_completion, todo);
    return kind;
  } catch (error) {
    if (error instanceof EffectRuntimeRequestError) return null;
    throw error;
  }
}
