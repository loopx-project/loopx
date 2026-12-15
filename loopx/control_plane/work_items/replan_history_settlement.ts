/** Replan history IO: qualify work through the existing settlement owner. */
import { settlementIdentity, type JsonObject } from "../effect_program.ts";
import { isAcceptedProgressWriteback } from "../quota/settlement_phase.ts";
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
import { isSideEffectFreeTurnArchivalRecord } from "../quota/side_effect_free_turn_archival_record.ts";
import {
  finishReplanHistory,
  periodicCandidateTurns,
  prepareReplanHistory,
  projectReplanHistory,
} from "./replan_history.ts";

interface SettlementCandidate {
  readonly agent: string;
  readonly turn: string;
  readonly key: string;
}

function scopedSettlementCandidates(
  runs: readonly unknown[],
  agentId: string | null,
  receiptKeys: ReadonlySet<string>,
): SettlementCandidate[] {
  const seen = new Set<string>();
  const candidates: SettlementCandidate[] = [];
  for (const raw of runs) {
    const row = jsonObject(raw);
    if (
      row === null ||
      typeof row.agent_id !== "string" || row.agent_id === "" ||
      (agentId !== null && row.agent_id !== agentId) ||
      typeof row.turn_id !== "string" || row.turn_id === ""
    ) continue;
    const key = JSON.stringify([row.agent_id, row.turn_id]);
    if (!receiptKeys.has(key) || seen.has(key)) continue;
    seen.add(key);
    candidates.push({ agent: row.agent_id, turn: row.turn_id, key });
  }
  return candidates;
}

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
  const checkpointsOnly = scope.checkpoints_only === true;
  const owner = parseQuotaAccountingOwner({runtimeRoot, goalId,
    goalRefValue: scope.goal_ref, sourceAdmissionValue: scope.source_admission});
  const withOwner = scope.borrow_source_admission === true
    ? withBorrowedQuotaAccountingOwner : withQuotaAccountingOwner;
  return await withOwner(owner, async () => {
    // Scope before ACKs too: a retired instance cannot reset the current lane.
    const runs = (Array.isArray(request.runs) ? request.runs : []).filter(
      raw => quotaOwnerOwnsProjection(owner, jsonObject(raw)?.goal_ref));
    const prepared = prepareReplanHistory({...request, runs});
    // Native continuation can observe a full segment before the periodic
    // interval. The markers are hints until the original settlement matches.
    const hints = new Map<string, JsonObject>();
    if (agentId && Array.isArray(request.bounded_progress)) {
      for (const value of request.bounded_progress) {
        const item = jsonObject(value);
        if (typeof item?.turn_instance_id === "string") hints.set(item.turn_instance_id, item);
      }
    }
    let periodicCandidates: readonly SettlementCandidate[] = [];
    const insufficient = (candidates: readonly SettlementCandidate[]) =>
      (checkpointsOnly || candidates.length < prepared.request.periodic) && !candidates.some(item => hints.has(item.turn));
    if (tolerate || checkpointsOnly) {
      // Non-periodic operations and already-fired progress/monitor triggers do not
      // consult periodic settlement counts. Only tolerant callers skip rollout and
      // run-index snapshot validation; strict callers keep baseline diagnostics.
      if (prepared.prePeriodicDone) {
        return finishReplanHistory(prepared);
      }
      periodicCandidates = periodicCandidateTurns(prepared).filter(
        candidate => (agentId === null || candidate.agent === agentId) && (!checkpointsOnly || hints.has(candidate.turn)),
      );
      // Only turns inside the current post-ACK lane window can contribute to
      // periodic_review_due. Tolerant callers skip rollout/index IO whenever the
      // post-ACK window cannot reach either checkpoint.
      if (insufficient(periodicCandidates)) {
        return finishReplanHistory(prepared, checkpointsOnly ? undefined : new Set());
      }
    }
    const rolloutSnapshot = await readGoalRolloutEventSnapshot(runtimeRoot, goalId);
    // Scheduler writeback returns only need the receipts they can read; a
    // damaged row is never a receipt. Settlement-authority callers keep the
    // strict view. Neither view reads an unterminated row the next append drops.
    const events = tolerate
      ? committedGoalRolloutEvents(rolloutSnapshot)
      : strictGoalRolloutEvents(rolloutSnapshot);
    const candidateAgents = tolerate ? new Set(periodicCandidates.map(item => item.agent)) : null;
    const candidateTurns = tolerate ? new Set(periodicCandidates.map(item => item.turn)) : null;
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
    // Apply explicit Agent scope before interpreting settlement receipts, as
    // the pure history owner does before counting work. Unscoped requests still
    // validate all contributing Agents; a scoped read cannot repair peer data.
    // Under strict mode, preserve full scoped per-turn settlement readback across
    // all matching rows before finishReplanHistory narrows periodic counting to
    // the current post-ACK window.
    const admittedCandidates = tolerate || checkpointsOnly
      ? periodicCandidates.filter(item => receiptKeys.has(item.key))
      : scopedSettlementCandidates(runs, agentId, receiptKeys);
    if (
      admittedCandidates.length === 0 ||
      (tolerate && insufficient(admittedCandidates))
    ) {
      return finishReplanHistory(prepared, checkpointsOnly ? undefined : new Set());
    }
    const snapshot = await readQuotaSettlementSnapshot(
      runtimeRoot,
      goalId,
      rolloutSnapshot,
      tolerate,
    );
    const qualified = new Set<string>();
    const checkpoints = new Map<string, string>();
    for (const candidate of admittedCandidates) {
      const settlement = readQuotaSettlementForAdmittedOwnerFromSnapshot({
        schema_version: QUOTA_SETTLEMENT_READBACK_REQUEST_SCHEMA,
        runtime_root: runtimeRoot, goal_id: goalId, agent_id: candidate.agent,
        turn_instance_id: candidate.turn, resolve_original_binding: true,
        infer_turn_instance_id: false, allow_unbound_binding: false,
      }, owner, snapshot);
      // A debit, a poll, an uncommitted attempt, or an administrative
      // side-effect-free archival closeout is insufficient. Accepted negative
      // work is not excluded merely because it produced no improvement.
      const writebackRun = jsonObject(settlement.writeback_run);
      const isSideEffectFreeArchival = writebackRun !== null && (
        isSideEffectFreeTurnArchivalRecord(writebackRun.side_effect_free_turn_archival)
        || isSideEffectFreeTurnArchivalRecord(writebackRun.blocked_retry)
      );
      if (jsonObject(settlement.progress)?.state === "settled" &&
          settlement.replay_phase === "settled" && writebackRun !== null &&
          settlement.monitor_phase !== "settled" && !isSideEffectFreeArchival) {
        qualified.add(candidate.key);
        const item = hints.get(candidate.turn);
        if (item && candidate.agent === agentId
            && writebackRun.turn_instance_id === candidate.turn && typeof item.todo_id === "string" && item.todo_id
            && item.todo_id === writebackRun.todo_id && typeof item.effect_id === "string" && item.effect_id
            && item.effect_id === jsonObject(writebackRun.settlement_identity)?.effect_id
            && jsonObject(settlement.spend_run) !== null
            && isAcceptedProgressWriteback(writebackRun, settlementIdentity({
              goal_id: goalId, agent_id: candidate.agent, todo_id: item.todo_id, turn_instance_id: candidate.turn,
            }))) {
          checkpoints.set(candidate.turn, item.todo_id);
        }
        if (tolerate && qualified.size >= prepared.request.periodic) {
          break;
        }
      }
    }
    return finishReplanHistory(prepared, checkpointsOnly ? undefined : qualified, checkpoints);
  });
}
