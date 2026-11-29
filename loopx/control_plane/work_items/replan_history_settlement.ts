/** Replan history IO: qualify work through the existing settlement owner. */
import type { JsonObject } from "../effect_program.ts";
import { jsonObject, optionalNonEmptyString, requireJsonObject } from "../runtime_decode.ts";
import {
  readQuotaSettlementSnapshot,
  readQuotaSettlementForAdmittedOwnerFromSnapshot,
  QUOTA_SETTLEMENT_READBACK_REQUEST_SCHEMA,
  validateQuotaSettlementScope,
} from "../quota/settlement_readback.ts";
import {
  committedGoalRolloutEvents,
  readGoalRolloutEventSnapshot,
  strictGoalRolloutEvents,
} from "../rollout_receipt_log.ts";
import { parseQuotaAccountingOwner, withQuotaAccountingOwner,
  withBorrowedQuotaAccountingOwner, quotaOwnerOwnsProjection } from "../quota/source_admission.ts";
import {
  finishReplanHistory,
  periodicCandidateTurns,
  prepareReplanHistory,
  projectReplanHistory,
} from "./replan_history.ts";

export async function projectSettledReplanHistory(value: unknown): Promise<JsonObject> {
  const request = requireJsonObject(value, "replan history");
  const source = request.settlement_source;
  // Historical callers retain their units until explicitly migrated.
  if (source == null) return projectReplanHistory(request);
  const agentId = optionalNonEmptyString(request.agent_id, "agent_id");
  const scope = requireJsonObject(source, "settlement source");
  const {runtimeRoot, goalId} = validateQuotaSettlementScope(
    scope.runtime_root,
    scope.goal_id,
  );
  const tolerateMalformedHistory = scope.tolerate_malformed_history;
  if (tolerateMalformedHistory !== undefined &&
      typeof tolerateMalformedHistory !== "boolean") {
    throw new Error("settlement_source.tolerate_malformed_history must be a boolean");
  }
  const tolerate = tolerateMalformedHistory === true;
  const owner = parseQuotaAccountingOwner({runtimeRoot, goalId,
    goalRefValue: scope.goal_ref, sourceAdmissionValue: scope.source_admission});
  const withOwner = scope.borrow_source_admission === true
    ? withBorrowedQuotaAccountingOwner : withQuotaAccountingOwner;
  return await withOwner(owner, async () => {
    // Scope before ACKs too: a retired instance cannot reset the current lane.
    const runs = (Array.isArray(request.runs) ? request.runs : []).filter(
      raw => quotaOwnerOwnsProjection(owner, jsonObject(raw)?.goal_ref));
    const prepared = prepareReplanHistory({...request, runs});
    // Non-periodic operations and already-fired progress/monitor triggers do not
    // consult periodic settlement counts; only strict callers must still validate
    // the rollout log.
    if (prepared.prePeriodicDone) {
      if (!tolerate) {
        strictGoalRolloutEvents(await readGoalRolloutEventSnapshot(runtimeRoot, goalId));
      }
      return finishReplanHistory(prepared);
    }
    const candidates = periodicCandidateTurns(prepared).filter(
      candidate => agentId === null || candidate.agent === agentId,
    );
    // Only turns inside the current post-ACK lane window can contribute to
    // periodic_review_due. When no candidate exists (or tolerant mode cannot
    // reach periodic_threshold), skip reading runs/index.jsonl altogether.
    if (candidates.length === 0 || (tolerate && candidates.length < prepared.request.periodic)) {
      if (!tolerate) {
        strictGoalRolloutEvents(await readGoalRolloutEventSnapshot(runtimeRoot, goalId));
      }
      return finishReplanHistory(prepared, new Set());
    }
    const rolloutSnapshot = await readGoalRolloutEventSnapshot(runtimeRoot, goalId);
    // Scheduler writeback returns only need the receipts they can read; a
    // damaged row is never a receipt. Settlement-authority callers keep the
    // strict view. Neither view reads an unterminated row the next append drops.
    const events = tolerate
      ? committedGoalRolloutEvents(rolloutSnapshot)
      : strictGoalRolloutEvents(rolloutSnapshot);
    const candidateAgents = new Set(candidates.map(item => item.agent));
    const candidateTurns = new Set(candidates.map(item => item.turn));
    const receiptKeys = new Set<string>();
    for (const event of events) {
      if (event.event_kind !== "quota_should_run" || event.goal_id !== goalId) continue;
      if (typeof event.agent_id !== "string" || typeof event.run_id !== "string") continue;
      if (!candidateAgents.has(event.agent_id) || !candidateTurns.has(event.run_id)) continue;
      if (!quotaOwnerOwnsProjection(owner, event.goal_ref)) continue;
      receiptKeys.add(JSON.stringify([event.agent_id, event.run_id]));
    }
    const admittedCandidates = candidates.filter(item => receiptKeys.has(item.key));
    // Rows without a matching should-run receipt cannot contribute either.
    if (admittedCandidates.length === 0 || (tolerate && admittedCandidates.length < prepared.request.periodic)) {
      return finishReplanHistory(prepared, new Set());
    }
    const snapshot = await readQuotaSettlementSnapshot(
      runtimeRoot,
      goalId,
      rolloutSnapshot,
      tolerate,
    );
    const qualified = new Set<string>();
    for (const candidate of admittedCandidates) {
      const settlement = readQuotaSettlementForAdmittedOwnerFromSnapshot({
        schema_version: QUOTA_SETTLEMENT_READBACK_REQUEST_SCHEMA,
        runtime_root: runtimeRoot, goal_id: goalId, agent_id: candidate.agent,
        turn_instance_id: candidate.turn, resolve_original_binding: true,
        infer_turn_instance_id: false, allow_unbound_binding: false,
      }, owner, snapshot);
      // A debit, a poll, or an uncommitted attempt is insufficient. Accepted
      // negative work is not excluded merely because it produced no improvement.
      if (jsonObject(settlement.progress)?.state === "settled" &&
          settlement.replay_phase === "settled" && settlement.writeback_run != null &&
          settlement.monitor_phase !== "settled") {
        qualified.add(candidate.key);
        if (tolerate && qualified.size >= prepared.request.periodic) {
          break;
        }
      }
    }
    return finishReplanHistory(prepared, qualified);
  });
}
