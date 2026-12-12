/** Reuse Quota's verified no-debit closeout for the same validated writeback. */
import { type BoundSettlementIdentity, type JsonObject } from "../effect_program.ts";
import { jsonObject } from "../runtime_decode.ts";
import transaction from "../turn_transaction_contract.json" with { type: "json" };
import { isTurnScopedSettlementOutcome } from "../work_items/delivery_outcome.ts";

export const blockedCloseout = transaction.blocked_closeout;

export function isBlockedCandidate(
  identity: BoundSettlementIdentity, result: JsonObject,
): boolean {
  const kind = result.result_kind;
  return (kind === "validated_progress" || kind === "repair_required" || kind === "replan_required")
    && result.delivery_outcome === "outcome_gap"
    && isTurnScopedSettlementOutcome(result.delivery_outcome, result.progress_observation,
      identity.todo_id ?? identity.replan_obligation_id);
}

/** The model supplies the observation. Only the Quota reader supplies closeout. */
export function hasBlockedCloseout(
  identity: BoundSettlementIdentity, result: JsonObject, writeback: JsonObject | null,
): boolean {
  const proof = jsonObject(writeback?.quota_closeout);
  const progress = jsonObject(proof?.progress);
  const fingerprint = jsonObject(result.progress_observation)?.fingerprint;
  return isBlockedCandidate(identity, result) && writeback?.ok === true && writeback.appended === true
    && writeback.completion == null && proof?.effect_id === identity.effect_id
    && typeof fingerprint === "string" && fingerprint.length > 0 && proof.observation_fingerprint === fingerprint
    && proof.replay_phase === "settled" && progress?.schema_version === "quota_settlement_progress_v0"
    && progress.state === "settled" && progress.next_step === null && progress.closeout_kind === blockedCloseout;
}
