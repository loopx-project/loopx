/** Replan history IO: qualify work through the existing settlement owner. */
import type { JsonObject } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { jsonObject, optionalNonEmptyString, requireJsonObject } from "../runtime_decode.ts";
import {
  type QuotaSettlementReadbackSnapshot,
  readQuotaSettlementSnapshot,
  readQuotaSettlementForAdmittedOwnerFromSnapshot,
  QUOTA_SETTLEMENT_READBACK_REQUEST_SCHEMA,
  validateQuotaSettlementScope,
} from "../quota/settlement_readback.ts";
import {
  type GoalRolloutEventSnapshot,
  committedGoalRolloutEvents,
  readGoalRolloutEventSnapshot,
  strictGoalRolloutEvents,
} from "../rollout_receipt_log.ts";
import { type QuotaAccountingOwner, parseQuotaAccountingOwner, withQuotaAccountingOwner,
  withBorrowedQuotaAccountingOwner, quotaOwnerOwnsProjection } from "../quota/source_admission.ts";
import { isSideEffectFreeTurnArchivalRecord } from "../quota/side_effect_free_turn_archival_record.ts";
import {
  finishReplanHistory,
  periodicCandidateTurns,
  prepareReplanHistory,
  projectReplanHistory,
} from "./replan_history.ts";

export const MAX_REPLAN_HISTORY_BATCH_ITEMS = 64;
export const REPLAN_HISTORY_BATCH_RESULT_SCHEMA = "replan_history_batch_result_v0";

interface SettlementCandidate {
  readonly agent: string;
  readonly turn: string;
  readonly key: string;
}

interface SharedSettlementReadContext {
  readonly runtimeRoot: string;
  readonly goalId: string;
  readonly owner: QuotaAccountingOwner;
  readonly tolerate: boolean;
  readonly checkpointsOnly: boolean;
  rolloutLoaded: boolean;
  rolloutSnapshot: GoalRolloutEventSnapshot | null;
  rolloutEvents: readonly JsonObject[] | null;
  settlementSnapshot: QuotaSettlementReadbackSnapshot | null;
  readonly qualificationCache: Map<string, { readonly settled: boolean; readonly todoId: string | null }>;
}

async function loadRolloutEvents(
  context: SharedSettlementReadContext,
): Promise<{ readonly snapshot: GoalRolloutEventSnapshot | null; readonly events: readonly JsonObject[] }> {
  if (!context.rolloutLoaded) {
    context.rolloutSnapshot = await readGoalRolloutEventSnapshot(
      context.runtimeRoot,
      context.goalId,
    );
    context.rolloutEvents = context.tolerate
      ? committedGoalRolloutEvents(context.rolloutSnapshot)
      : strictGoalRolloutEvents(context.rolloutSnapshot);
    context.rolloutLoaded = true;
  }
  return {
    snapshot: context.rolloutSnapshot,
    events: context.rolloutEvents ?? [],
  };
}

async function loadSettlementSnapshot(
  context: SharedSettlementReadContext,
): Promise<QuotaSettlementReadbackSnapshot> {
  if (context.settlementSnapshot === null) {
    const { snapshot } = await loadRolloutEvents(context);
    context.settlementSnapshot = await readQuotaSettlementSnapshot(
      context.runtimeRoot,
      context.goalId,
      snapshot,
      context.tolerate,
    );
  }
  return context.settlementSnapshot;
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

async function evaluateSettledReplanItem(
  request: JsonObject,
  runs: readonly unknown[],
  context: SharedSettlementReadContext,
): Promise<JsonObject> {
  const agentId = optionalNonEmptyString(request.agent_id, "agent_id");
  const prepared = prepareReplanHistory({ ...request, runs });
  if (context.checkpointsOnly) return finishReplanHistory(prepared);
  let periodicCandidates: readonly SettlementCandidate[] = [];
  if (context.tolerate) {
    if (prepared.prePeriodicDone) {
      return finishReplanHistory(prepared);
    }
    periodicCandidates = periodicCandidateTurns(prepared).filter(
      candidate => (agentId === null || candidate.agent === agentId),
    );
    if (periodicCandidates.length < prepared.request.periodic) {
      return finishReplanHistory(prepared, new Map());
    }
  }
  const { events } = await loadRolloutEvents(context);
  const candidateAgents = context.tolerate
    ? new Set(periodicCandidates.map(item => item.agent))
    : null;
  const candidateTurns = context.tolerate
    ? new Set(periodicCandidates.map(item => item.turn))
    : null;
  const receiptKeys = new Set<string>();
  for (const event of events) {
    if (event.event_kind !== "quota_should_run" || event.goal_id !== context.goalId) continue;
    if (typeof event.agent_id !== "string" || typeof event.run_id !== "string") continue;
    if (
      candidateAgents !== null &&
      candidateTurns !== null &&
      (!candidateAgents.has(event.agent_id) || !candidateTurns.has(event.run_id))
    ) continue;
    if (!quotaOwnerOwnsProjection(context.owner, event.goal_ref)) continue;
    receiptKeys.add(JSON.stringify([event.agent_id, event.run_id]));
  }
  const admittedCandidates = context.tolerate
    ? periodicCandidates.filter(item => receiptKeys.has(item.key))
    : scopedSettlementCandidates(runs, agentId, receiptKeys);
  if (
    admittedCandidates.length === 0 ||
    (context.tolerate && admittedCandidates.length < prepared.request.periodic)
  ) {
    return finishReplanHistory(prepared, new Map());
  }
  const snapshot = await loadSettlementSnapshot(context);
  const qualified = new Map<string, string | null>();
  for (const candidate of admittedCandidates) {
    let outcome = context.qualificationCache.get(candidate.key);
    if (outcome === undefined) {
      const settlement = readQuotaSettlementForAdmittedOwnerFromSnapshot({
        schema_version: QUOTA_SETTLEMENT_READBACK_REQUEST_SCHEMA,
        runtime_root: context.runtimeRoot,
        goal_id: context.goalId,
        agent_id: candidate.agent,
        turn_instance_id: candidate.turn,
        resolve_original_binding: true,
        infer_turn_instance_id: false,
        allow_unbound_binding: false,
      }, context.owner, snapshot);
      const writebackRun = jsonObject(settlement.writeback_run);
      const isSideEffectFreeArchival = writebackRun !== null && (
        isSideEffectFreeTurnArchivalRecord(writebackRun.side_effect_free_turn_archival)
        || isSideEffectFreeTurnArchivalRecord(writebackRun.blocked_retry)
      );
      if (jsonObject(settlement.progress)?.state === "settled" &&
          settlement.replay_phase === "settled" && writebackRun !== null &&
          settlement.monitor_phase !== "settled" && !isSideEffectFreeArchival) {
        const identity = jsonObject(jsonObject(jsonObject(settlement.identity)?.result)?.value);
        const todoId = typeof identity?.todo_id === "string" && identity.todo_id === writebackRun.todo_id
          ? identity.todo_id : null;
        outcome = { settled: true, todoId };
      } else {
        outcome = { settled: false, todoId: null };
      }
      context.qualificationCache.set(candidate.key, outcome);
    }
    if (outcome.settled) {
      qualified.set(candidate.key, outcome.todoId);
      if (context.tolerate && qualified.size >= prepared.request.periodic) {
        break;
      }
    }
  }
  return finishReplanHistory(prepared, qualified);
}

function parseBatchItems(request: JsonObject): {
  readonly sharedBase: JsonObject;
  readonly items: readonly JsonObject[];
} {
  if (request.schema_version !== "replan_history_request_v0") {
    throw new EffectRuntimeRequestError("unsupported replan history batch schema_version");
  }
  const rawItems = request.items;
  if (!Array.isArray(rawItems) || rawItems.length === 0 || rawItems.length > MAX_REPLAN_HISTORY_BATCH_ITEMS) {
    throw new EffectRuntimeRequestError(
      `replan history batch items must be a non-empty array of at most ${MAX_REPLAN_HISTORY_BATCH_ITEMS} objects`,
    );
  }
  const items: JsonObject[] = [];
  for (let index = 0; index < rawItems.length; index += 1) {
    const item = jsonObject(rawItems[index]);
    if (item === null) {
      throw new EffectRuntimeRequestError(`replan history batch items[${index}] must be an object`);
    }
    if (item.operation === "batch") {
      throw new EffectRuntimeRequestError(`replan history batch items[${index}] cannot nest batch operation`);
    }
    if ("settlement_source" in item && item.settlement_source !== undefined) {
      throw new EffectRuntimeRequestError(
        `replan history batch items[${index}] must not override settlement_source`,
      );
    }
    items.push(item);
  }
  const sharedBase: JsonObject = {};
  for (const [key, entry] of Object.entries(request)) {
    if (key !== "items" && key !== "operation") {
      sharedBase[key] = entry;
    }
  }
  return { sharedBase, items };
}

export async function projectSettledReplanHistory(value: unknown): Promise<JsonObject> {
  const request = requireJsonObject(value, "replan history");
  const source = request.settlement_source;
  const isBatch = request.operation === "batch";
  if (source == null) {
    if (!isBatch) return projectReplanHistory(request);
    const { sharedBase, items } = parseBatchItems(request);
    return {
      schema_version: REPLAN_HISTORY_BATCH_RESULT_SCHEMA,
      results: items.map(item => projectReplanHistory({ ...sharedBase, ...item })),
    };
  }
  const batchSpec = isBatch ? parseBatchItems(request) : null;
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
    const context: SharedSettlementReadContext = {
      runtimeRoot,
      goalId,
      owner,
      tolerate,
      checkpointsOnly: scope.checkpoints_only === true,
      rolloutLoaded: false,
      rolloutSnapshot: null,
      rolloutEvents: null,
      settlementSnapshot: null,
      qualificationCache: new Map(),
    };
    if (batchSpec === null) {
      return await evaluateSettledReplanItem(request, runs, context);
    }
    const results: JsonObject[] = [];
    for (const item of batchSpec.items) {
      results.push(
        await evaluateSettledReplanItem({ ...batchSpec.sharedBase, ...item }, runs, context),
      );
    }
    return {
      schema_version: REPLAN_HISTORY_BATCH_RESULT_SCHEMA,
      results,
    };
  });
}
