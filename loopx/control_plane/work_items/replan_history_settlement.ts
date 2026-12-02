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
    // consult periodic settlement counts. Only tolerant callers skip rollout and
    // run-index snapshot validation; strict callers keep baseline diagnostics.
    if (tolerate && prepared.prePeriodicDone) {
      return finishReplanHistory(prepared);
    }
    const candidates = prepared.prePeriodicDone
      ? []
      : periodicCandidateTurns(prepared).filter(
          candidate => agentId === null || candidate.agent === agentId,
        );
    // Only turns inside the current post-ACK lane window can contribute to
    // periodic_review_due. Tolerant callers skip rollout/index IO whenever the
    // post-ACK window cannot reach periodic_threshold.
    if (tolerate && (candidates.length === 0 || candidates.length < prepared.request.periodic)) {
      return finishReplanHistory(prepared, new Set());
    }
    const rolloutSnapshot = await readGoalRolloutEventSnapshot(runtimeRoot, goalId);
    // Scheduler writeback returns only need the receipts they can read; a
    // damaged row is never a receipt. Settlement-authority callers keep the
    // strict view. Neither view reads an unterminated row the next append drops.
    const events = tolerate
      ? committedGoalRolloutEvents(rolloutSnapshot)
      : strictGoalRolloutEvents(rolloutSnapshot);
    const candidateAgents = tolerate ? new Set(candidates.map(item => item.agent)) : null;
    const candidateTurns = tolerate ? new Set(candidates.map(item => item.turn)) : null;
    const receiptKeys = new Set<string>();
    for (const event of events) {
      if (event.event_kind !== "quota_should_run" || event.goal_id !== goalId) continue;
      if (typeof event.agent_id !== "string" || typeof event.run_id !== "string") continue;
      if (
        candidateAgents !== null &&
        candidateTurns !== null &&
        (!candidateAgents.has(event.agent_id) || !candidateTurns.has(event.run_id))
      ) continue;
      if (!quotaOwnerOwnsProjection(owner, event.goal_ref)) continue;
      receiptKeys.add(JSON.stringify([event.agent_id, event.run_id]));
    }
    const admittedCandidates = candidates.filter(item => receiptKeys.has(item.key));
    if (tolerate) {
      // Rows without a matching should-run receipt cannot contribute either.
      if (admittedCandidates.length === 0 || admittedCandidates.length < prepared.request.periodic) {
        return finishReplanHistory(prepared, new Set());
      }
    } else {
      // Strict callers preserve baseline Run-index snapshot validation whenever
      // any scoped history row matches a should-run receipt, even on early-return
      // operations or an empty post-ACK window.
      const hasMatchingReceipt = admittedCandidates.length > 0 || runs.some(raw => {
        const row = jsonObject(raw);
        return row !== null && typeof row.agent_id === "string" && row.agent_id !== "" &&
          (agentId === null || row.agent_id === agentId) &&
          typeof row.turn_id === "string" && row.turn_id !== "" &&
          receiptKeys.has(JSON.stringify([row.agent_id, row.turn_id]));
      });
      if (!hasMatchingReceipt) {
        return finishReplanHistory(prepared, new Set());
      }
    }
    const snapshot = await readQuotaSettlementSnapshot(
      runtimeRoot,
      goalId,
      rolloutSnapshot,
      tolerate,
    );
    if (prepared.prePeriodicDone || admittedCandidates.length === 0) {
      return finishReplanHistory(prepared, new Set());
    }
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
