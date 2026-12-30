/**
 * TypeScript single-authority policy for goal semantic run-context retention
 * and lane-scoped recent-run drill-down window selection.
 *
 * Composes `qualifySettlementHistory` in-process so semantic-slot selection
 * and blocked-retry / administrative-replan filtering execute in one crossing.
 */

import { stripPythonWhitespace } from "../coordination/python_whitespace.ts";
import type { JsonObject, JsonValue } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { compactGoalVisionPacket } from "../goals/goal_vision_packet_policy.ts";
import { compactVisionCheckpoint } from "./run_compaction_policy.ts";
import { qualifySettlementHistory } from "../quota/settlement_phase.ts";
import {
  jsonObject,
  requireJsonObject,
  requireNonEmptyString,
} from "../runtime_decode.ts";
import {
  isProgressDeliveryOutcome,
  MATERIAL_DELIVERY_OUTCOMES,
} from "../work_items/delivery_outcome.ts";

export const RUN_CONTEXT_RETENTION_REQUEST_SCHEMA =
  "run_context_retention_policy_request_v0";
export const RUN_CONTEXT_RETENTION_RESULT_SCHEMA =
  "run_context_retention_policy_result_v0";
export const GOAL_SEMANTIC_HISTORY_SCHEMA_VERSION = "goal_semantic_history_v0";

export const DEFAULT_AUTONOMOUS_REPLAN_PERIODIC_LOOKBACK = 18;
// Retain enough leading unchanged monitor polls for dead_monitor_repeat (6) and
// monitor_debt_arbitration (12) without letting quiet liveness polls evict work.
export const DEFAULT_LANE_UNCHANGED_MONITOR_LOOKBACK = 12;
const RECOMMENDED_ACTION_SOURCE_EXPLICIT = "explicit_arg";
const PROGRESS_OBSERVATION_SCHEMA_VERSION = "typed_progress_observation_v0";
const PROGRESS_RESULT_CLASS_ADVANCED = "advanced";

const MATERIAL_OUTCOME_SET: ReadonlySet<string> = new Set(
  MATERIAL_DELIVERY_OUTCOMES,
);
const OUTCOME_VISION_CHECKPOINT_TRIGGER_KINDS: ReadonlySet<string> = new Set([
  "autonomous_replan_recorded",
  "material_delivery_outcome",
]);
const DEFAULT_NEUTRAL_CLASSIFICATIONS: ReadonlySet<string> = new Set([
  "quota_slot_spent",
  "quota_slot_voided",
  "delivery_completion_spend_accounted_v0",
  "replan_noop",
  "repair_noop",
  "side_effect_free_turn_archived",
]);

const SLOT_LANE_STEP = 1 << 0;
const SLOT_VISION_CHECKPOINT = 1 << 1;
const SLOT_AGENT_VISION = 1 << 2;
const SLOT_OUTCOME_CHECKPOINT = 1 << 3;
const SLOT_REPLAN_ACK = 1 << 4;
const SLOT_REPLAN_FEEDBACK = 1 << 5;
const SLOT_MATERIAL_MILESTONE = 1 << 6;
const SLOT_EVIDENCE_DELIVERY = 1 << 7;
const CHECKPOINT_SLOTS =
  SLOT_VISION_CHECKPOINT | SLOT_AGENT_VISION | SLOT_OUTCOME_CHECKPOINT;
const ALL_AGENT_SLOTS = (1 << 8) - 1;

function pythonTruthyString(value: unknown): string {
  if (
    value === null ||
    value === undefined ||
    value === false ||
    value === 0 ||
    value === ""
  ) {
    return "";
  }
  if (Array.isArray(value) && value.length === 0) return "";
  if (
    typeof value === "object" &&
    Object.keys(value as Record<string, unknown>).length === 0
  ) {
    return "";
  }
  if (typeof value === "string") return value;
  if (typeof value === "boolean") return value ? "True" : "";
  return String(value);
}

function strippedText(value: unknown): string {
  const raw = pythonTruthyString(value);
  return raw ? stripPythonWhitespace(raw) : "";
}

function agentIdForRun(run: JsonObject): string {
  const rawAgent = run.agent_id;
  if (typeof rawAgent === "string" && rawAgent.length > 0) {
    return stripPythonWhitespace(rawAgent);
  }
  if (pythonTruthyString(rawAgent)) {
    return strippedText(rawAgent);
  }
  const checkpoint = jsonObject(run.vision_checkpoint);
  if (checkpoint !== null && pythonTruthyString(checkpoint.agent_id)) {
    return strippedText(checkpoint.agent_id);
  }
  const vision = jsonObject(run.agent_vision);
  if (vision !== null && pythonTruthyString(vision.agent_id)) {
    return strippedText(vision.agent_id);
  }
  return "";
}

function runHistoryMonitorTarget(run: JsonObject): JsonObject | null {
  const target = jsonObject(run.monitor_target);
  if (target !== null) return target;
  const event = jsonObject(run.monitor_event);
  if (event !== null) {
    const nested = jsonObject(event.monitor_target);
    if (nested !== null) return nested;
  }
  return null;
}

function runHistoryAgentId(run: JsonObject): string | null {
  const direct = strippedText(run.agent_id);
  if (direct) return direct;
  const target = runHistoryMonitorTarget(run);
  if (target !== null) {
    const nested = strippedText(target.agent_id);
    return nested || null;
  }
  return null;
}

function runHasRecommendationDecision(run: JsonObject): boolean {
  const resolution = jsonObject(run.recommended_action_resolution);
  if (resolution === null) return false;
  if (resolution.recommended_action_source === RECOMMENDED_ACTION_SOURCE_EXPLICIT) {
    return true;
  }
  return Boolean(pythonTruthyString(resolution.step_revision));
}

function runHasOutcomeVisionCheckpoint(run: JsonObject): boolean {
  const checkpoint = jsonObject(run.vision_checkpoint);
  if (checkpoint === null) return false;
  const triggers = Array.isArray(checkpoint.triggers) ? checkpoint.triggers : [];
  for (const raw of triggers) {
    const trigger = jsonObject(raw);
    if (
      trigger !== null &&
      OUTCOME_VISION_CHECKPOINT_TRIGGER_KINDS.has(strippedText(trigger.kind))
    ) {
      return true;
    }
  }
  return false;
}

function autonomousReplanAckRecorded(run: JsonObject): boolean {
  const ack = jsonObject(run.autonomous_replan_ack);
  if (ack === null || ack.recorded !== true) return false;
  const delta = jsonObject(ack.semantic_delta);
  return delta !== null && delta.accepted === true;
}

function isNonMaterialMonitorPoll(run: JsonObject): boolean {
  if (strippedText(run.classification) !== "quota_monitor_poll") {
    return false;
  }
  const monitorEvent = jsonObject(run.monitor_event);
  if (monitorEvent !== null && monitorEvent.material_change === true) {
    return false;
  }
  return run.material_change !== true;
}

function isEvidenceDeliveryRun(run: JsonObject): boolean {
  if (!isProgressDeliveryOutcome(run.delivery_outcome)) return false;
  const observation = jsonObject(run.progress_observation);
  if (observation === null) return false;
  const todoId = run.todo_id;
  const evidenceIds = observation.evidence_ids;
  return Boolean(
    observation.schema_version === PROGRESS_OBSERVATION_SCHEMA_VERSION &&
      observation.result_class === PROGRESS_RESULT_CLASS_ADVANCED &&
      pythonTruthyString(todoId) &&
      observation.work_item_id === todoId &&
      Array.isArray(evidenceIds) &&
      evidenceIds.length > 0 &&
      evidenceIds.every(
        (ref) => typeof ref === "string" && stripPythonWhitespace(ref).length > 0,
      ),
  );
}

export interface AgentSemanticSlotSelection {
  readonly agent_id: string;
  readonly vision_retired_run_index: number | null;
  readonly slot_indexes: Readonly<Record<string, number>>;
}

export interface SemanticHistorySelection {
  readonly latest_owner_correction_index: number | null;
  /** Latest unsuperseded rows, including currently expired timers. */
  readonly retry_candidate_indexes: readonly number[];
  readonly active_blocked_retry_indexes: readonly number[];
  readonly qualified_candidate_count: number;
  readonly agents: readonly AgentSemanticSlotSelection[];
}

interface MutableAgentSelection {
  agentId: string;
  visionRetiredRunIndex: number | null;
  slotIndexes: Record<string, number>;
}

export function selectGoalSemanticHistoryFromRuns(
  runs: readonly JsonObject[],
  observedAt: string,
): SemanticHistorySelection {
  const contexts = new Map<string, MutableAgentSelection>();
  const agentMasks = new Map<string, number>();
  let latestOwnerCorrectionIndex: number | null = null;
  const seenRetryTodos = new Set<string>();
  const retryCandidates: number[] = [];
  const outcomeCandidates = new Map<string, number[]>();
  const milestoneCandidates = new Map<string, number[]>();

  for (let index = 0; index < runs.length; index += 1) {
    const run = runs[index];
    if (
      latestOwnerCorrectionIndex === null &&
      jsonObject(run.human_reward) !== null
    ) {
      latestOwnerCorrectionIndex = index;
    }

    const agentId = agentIdForRun(run);
    if (!agentId) continue;

    const rawTodo = run.todo_id;
    if (pythonTruthyString(rawTodo)) {
      const todoId = strippedText(rawTodo);
      if (todoId) {
        const rawCls = run.classification;
        const classification =
          typeof rawCls === "string" ? rawCls : pythonTruthyString(rawCls);
        if (
          !classification.startsWith("quota_slot_") &&
          !classification.startsWith("quota_scheduler_")
        ) {
          const retryKey = `${agentId}\u0000${todoId}`;
          if (!seenRetryTodos.has(retryKey)) {
            seenRetryTodos.add(retryKey);
            if ("blocked_retry" in run) {
              retryCandidates.push(index);
            }
          }
        }
      }
    }

    let context = contexts.get(agentId);
    let mask: number;
    if (context === undefined) {
      context = {
        agentId,
        visionRetiredRunIndex: null,
        slotIndexes: {},
      };
      contexts.set(agentId, context);
      mask = 0;
    } else {
      mask = agentMasks.get(agentId) ?? 0;
      if (mask === ALL_AGENT_SLOTS) continue;
    }

    if (
      !(mask & SLOT_LANE_STEP) &&
      "recommended_action_resolution" in run &&
      run.agent_id === agentId &&
      runHasRecommendationDecision(run)
    ) {
      context.slotIndexes.latest_lane_step_run = index;
      mask |= SLOT_LANE_STEP;
    }

    const checkpoint =
      (mask & CHECKPOINT_SLOTS) !== CHECKPOINT_SLOTS
        ? jsonObject(run.vision_checkpoint)
        : null;

    if (!(mask & SLOT_VISION_CHECKPOINT) && checkpoint !== null) {
      context.slotIndexes.latest_vision_checkpoint_run = index;
      mask |= SLOT_VISION_CHECKPOINT;
    }

    if (!(mask & SLOT_AGENT_VISION)) {
      if (
        checkpoint !== null &&
        checkpoint.satisfied === true &&
        strippedText(checkpoint.decision) === "retired_or_superseded"
      ) {
        context.visionRetiredRunIndex = index;
        mask |= SLOT_AGENT_VISION;
      } else if (jsonObject(run.agent_vision) !== null) {
        context.slotIndexes.latest_agent_vision_run = index;
        mask |= SLOT_AGENT_VISION;
      }
    }

    if (
      !(mask & SLOT_OUTCOME_CHECKPOINT) &&
      checkpoint !== null &&
      runHasOutcomeVisionCheckpoint(run)
    ) {
      if (pythonTruthyString(run.replan_obligation_id)) {
        const list = outcomeCandidates.get(agentId);
        if (list) list.push(index);
        else outcomeCandidates.set(agentId, [index]);
      } else {
        const pending = outcomeCandidates.get(agentId);
        if (pending !== undefined) {
          pending.push(index);
        } else {
          context.slotIndexes.latest_outcome_vision_checkpoint_run = index;
        }
        mask |= SLOT_OUTCOME_CHECKPOINT;
      }
    }

    if (
      !(mask & SLOT_REPLAN_ACK) &&
      "autonomous_replan_ack" in run &&
      autonomousReplanAckRecorded(run)
    ) {
      context.slotIndexes.latest_autonomous_replan_ack_run = index;
      mask |= SLOT_REPLAN_ACK;
    }

    if (
      !(mask & SLOT_REPLAN_FEEDBACK) &&
      jsonObject(run.replan_ack_feedback) !== null
    ) {
      context.slotIndexes.latest_replan_ack_feedback_run = index;
      mask |= SLOT_REPLAN_FEEDBACK;
    }

    if (!(mask & SLOT_MATERIAL_MILESTONE)) {
      const rawOutcome = run.delivery_outcome;
      if (rawOutcome !== null && rawOutcome !== undefined) {
        const outcomeText = strippedText(rawOutcome);
        if (MATERIAL_OUTCOME_SET.has(outcomeText)) {
          if (pythonTruthyString(run.replan_obligation_id)) {
            const list = milestoneCandidates.get(agentId);
            if (list) list.push(index);
            else milestoneCandidates.set(agentId, [index]);
          } else {
            const pending = milestoneCandidates.get(agentId);
            if (pending !== undefined) {
              pending.push(index);
            } else {
              context.slotIndexes.latest_material_milestone_run = index;
            }
            mask |= SLOT_MATERIAL_MILESTONE;
          }
        }
      }
    }

    if (
      !(mask & SLOT_EVIDENCE_DELIVERY) &&
      "progress_observation" in run &&
      isEvidenceDeliveryRun(run)
    ) {
      context.slotIndexes.latest_evidence_delivery_run = index;
      mask |= SLOT_EVIDENCE_DELIVERY;
    }

    agentMasks.set(agentId, mask);
  }

  // Qualify only the minimal candidate subset via the single settlement owner.
  const needed = new Set<number>(retryCandidates);
  for (const group of [outcomeCandidates, milestoneCandidates]) {
    for (const indexes of group.values()) {
      for (const index of indexes) {
        if (pythonTruthyString(runs[index].replan_obligation_id)) {
          needed.add(index);
        }
      }
    }
  }

  const acceptedBlockedReplans = new Set<number>();
  const activeTurnRetries = new Set<number>();
  if (needed.size > 0) {
    const subsetIndices = [...needed].sort((a, b) => a - b);
    const subsetRuns = subsetIndices.map((idx) => runs[idx]);
    const qualification = qualifySettlementHistory(subsetRuns, observedAt);
    for (const pos of qualification.accepted_indexes) {
      acceptedBlockedReplans.add(subsetIndices[pos]);
    }
    for (const pos of qualification.active_retry_indexes) {
      activeTurnRetries.add(subsetIndices[pos]);
    }
  }

  const activeBlockedRetryIndexes = retryCandidates.filter((idx) =>
    activeTurnRetries.has(idx),
  );
  for (const [agentId, candidates] of outcomeCandidates.entries()) {
    const context = contexts.get(agentId)!;
    for (const index of candidates) {
      if (!acceptedBlockedReplans.has(index)) {
        context.slotIndexes.latest_outcome_vision_checkpoint_run = index;
        break;
      }
    }
  }
  for (const [agentId, candidates] of milestoneCandidates.entries()) {
    const context = contexts.get(agentId)!;
    for (const index of candidates) {
      if (!acceptedBlockedReplans.has(index)) {
        context.slotIndexes.latest_material_milestone_run = index;
        break;
      }
    }
  }

  const agents: AgentSemanticSlotSelection[] = [];
  for (const context of contexts.values()) {
    if (
      Object.keys(context.slotIndexes).length > 0 ||
      context.visionRetiredRunIndex !== null
    ) {
      agents.push({
        agent_id: context.agentId,
        vision_retired_run_index: context.visionRetiredRunIndex,
        slot_indexes: context.slotIndexes,
      });
    }
  }

  return {
    latest_owner_correction_index: latestOwnerCorrectionIndex,
    retry_candidate_indexes: retryCandidates,
    active_blocked_retry_indexes: activeBlockedRetryIndexes,
    qualified_candidate_count: needed.size,
    agents,
  };
}

export function goalSemanticHistoryFromRuns(
  runs: readonly JsonObject[],
  observedAt: string,
): JsonObject {
  const selection = selectGoalSemanticHistoryFromRuns(runs, observedAt);
  const agents: JsonObject[] = selection.agents.map((entry) => {
    const ctx: JsonObject = { agent_id: entry.agent_id };
    if (entry.vision_retired_run_index !== null) {
      ctx.vision_retired_at = (runs[entry.vision_retired_run_index].generated_at ??
        null) as JsonValue;
    }
    for (const [field, idx] of Object.entries(entry.slot_indexes)) {
      if (idx !== undefined) {
        ctx[field] = runs[idx];
      }
    }
    return ctx;
  });
  const result: JsonObject = {
    schema_version: GOAL_SEMANTIC_HISTORY_SCHEMA_VERSION,
    active_blocked_retry_runs: selection.active_blocked_retry_indexes.map(
      (idx) => runs[idx],
    ),
    agents,
  };
  if (selection.latest_owner_correction_index !== null) {
    result.latest_owner_correction_run =
      runs[selection.latest_owner_correction_index];
  }
  return result;
}

export function selectLatestRunsWithAgentContext(
  runs: readonly JsonObject[],
  limit: number,
  agentLaneId: string | null = null,
  periodicLookback: number = DEFAULT_AUTONOMOUS_REPLAN_PERIODIC_LOOKBACK,
  neutralClassifications: ReadonlySet<string> = DEFAULT_NEUTRAL_CLASSIFICATIONS,
  monitorLookback: number = DEFAULT_LANE_UNCHANGED_MONITOR_LOOKBACK,
): number[] {
  const bounded = Math.max(0, Math.trunc(limit));
  const goalCount = Math.min(bounded, runs.length);
  const goalIndexes: number[] = [];
  for (let i = 0; i < goalCount; i += 1) goalIndexes.push(i);
  if (!agentLaneId) return goalIndexes;

  const lookback = Math.max(0, Math.trunc(periodicLookback));
  const boundedMonitorLookback = Math.max(0, Math.trunc(monitorLookback));
  let lanePresent = false;
  const lanePositions: number[] = [];
  const monitorPositions: number[] = [];
  for (let position = 0; position < runs.length; position += 1) {
    const run = runs[position];
    const attributed = runHistoryAgentId(run);
    if (attributed === agentLaneId) {
      lanePresent = true;
    } else if (attributed !== null) {
      continue;
    }
    const isAck = autonomousReplanAckRecorded(run);
    if (!isAck && isNonMaterialMonitorPoll(run)) {
      if (monitorPositions.length < boundedMonitorLookback) {
        monitorPositions.push(position);
      }
      continue;
    }
    if (lanePositions.length < lookback) {
      const classification = strippedText(run.classification);
      if (neutralClassifications.has(classification) && !isAck) {
        continue;
      }
      lanePositions.push(position);
    }
    if (lanePresent && lanePositions.length >= lookback) {
      break;
    }
  }
  if (!lanePresent) return goalIndexes;

  const merged = new Set<number>(goalIndexes);
  for (const pos of lanePositions.slice(0, lookback)) {
    merged.add(pos);
  }
  for (const pos of monitorPositions.slice(0, boundedMonitorLookback)) {
    merged.add(pos);
  }
  return [...merged].sort((a, b) => a - b);
}

export function latestRunsWithAgentContext(
  runs: readonly JsonObject[],
  limit: number,
  agentLaneId: string | null = null,
  periodicLookback: number = DEFAULT_AUTONOMOUS_REPLAN_PERIODIC_LOOKBACK,
  neutralClassifications: ReadonlySet<string> = DEFAULT_NEUTRAL_CLASSIFICATIONS,
  monitorLookback: number = DEFAULT_LANE_UNCHANGED_MONITOR_LOOKBACK,
): JsonObject[] {
  return selectLatestRunsWithAgentContext(
    runs,
    limit,
    agentLaneId,
    periodicLookback,
    neutralClassifications,
    monitorLookback,
  ).map((idx) => runs[idx]);
}

function requireRunsArray(value: unknown): JsonObject[] {
  if (!Array.isArray(value)) {
    throw new EffectRuntimeRequestError("runs must be an array");
  }
  const out: JsonObject[] = [];
  for (let i = 0; i < value.length; i += 1) {
    const item = jsonObject(value[i]);
    if (item === null) {
      throw new EffectRuntimeRequestError(`runs[${i}] must be an object`);
    }
    out.push(item);
  }
  return out;
}

export function evaluateRunContextRetentionPolicy(
  rawParams: JsonObject,
): JsonObject {
  const params = requireJsonObject(rawParams, "run context retention request");
  const schemaVersion = requireNonEmptyString(
    params.schema_version,
    "schema_version",
  );
  if (schemaVersion !== RUN_CONTEXT_RETENTION_REQUEST_SCHEMA) {
    throw new EffectRuntimeRequestError(
      `unsupported schema_version for runtime.run_context_retention.project: ${schemaVersion}`,
    );
  }
  const operation = requireNonEmptyString(params.operation, "operation");

  switch (operation) {
    case "compact_semantic_visions": {
      const runs = requireRunsArray(params.runs).map(run => {
        const vision = compactGoalVisionPacket(run.agent_vision);
        const checkpoint = compactVisionCheckpoint(run.vision_checkpoint);
        return {
          ...(vision && {agent_vision: vision}),
          ...(checkpoint && {vision_checkpoint: checkpoint}),
        };
      });
      return {schema_version: RUN_CONTEXT_RETENTION_RESULT_SCHEMA, operation, runs};
    }
    case "select_semantic_history": {
      const runs = requireRunsArray(params.runs);
      const observedAt = requireNonEmptyString(params.observed_at, "observed_at");
      const selection = selectGoalSemanticHistoryFromRuns(runs, observedAt);
      return {
        schema_version: RUN_CONTEXT_RETENTION_RESULT_SCHEMA,
        operation,
        latest_owner_correction_index: selection.latest_owner_correction_index,
        retry_candidate_indexes: [...selection.retry_candidate_indexes],
        active_blocked_retry_indexes: [...selection.active_blocked_retry_indexes],
        qualified_candidate_count: selection.qualified_candidate_count,
        agents: selection.agents.map((entry) => ({
          agent_id: entry.agent_id,
          vision_retired_run_index: entry.vision_retired_run_index,
          slot_indexes: { ...entry.slot_indexes },
        })),
      };
    }
    case "select_latest_runs_window": {
      const runs = requireRunsArray(params.runs);
      if (typeof params.limit !== "number" || !Number.isInteger(params.limit)) {
        throw new EffectRuntimeRequestError("limit must be an integer");
      }
      let agentLaneId: string | null = null;
      if (params.agent_lane_id !== undefined && params.agent_lane_id !== null) {
        if (typeof params.agent_lane_id !== "string") {
          throw new EffectRuntimeRequestError("agent_lane_id must be a string or null");
        }
        agentLaneId = params.agent_lane_id;
      }
      let lookback = DEFAULT_AUTONOMOUS_REPLAN_PERIODIC_LOOKBACK;
      if (params.periodic_lookback !== undefined && params.periodic_lookback !== null) {
        if (
          typeof params.periodic_lookback !== "number" ||
          !Number.isInteger(params.periodic_lookback)
        ) {
          throw new EffectRuntimeRequestError("periodic_lookback must be an integer");
        }
        lookback = params.periodic_lookback;
      }
      let neutralSet = DEFAULT_NEUTRAL_CLASSIFICATIONS;
      if (
        params.neutral_classifications !== undefined &&
        params.neutral_classifications !== null
      ) {
        if (!Array.isArray(params.neutral_classifications)) {
          throw new EffectRuntimeRequestError(
            "neutral_classifications must be an array of strings",
          );
        }
        const entries: string[] = [];
        for (const item of params.neutral_classifications) {
          if (typeof item !== "string") {
            throw new EffectRuntimeRequestError(
              "neutral_classifications entries must be strings",
            );
          }
          entries.push(item);
        }
        neutralSet = new Set(entries);
      }
      let monitorLookback = DEFAULT_LANE_UNCHANGED_MONITOR_LOOKBACK;
      if (params.monitor_lookback !== undefined && params.monitor_lookback !== null) {
        if (
          typeof params.monitor_lookback !== "number" ||
          !Number.isInteger(params.monitor_lookback)
        ) {
          throw new EffectRuntimeRequestError("monitor_lookback must be an integer");
        }
        monitorLookback = params.monitor_lookback;
      }
      return {
        schema_version: RUN_CONTEXT_RETENTION_RESULT_SCHEMA,
        operation,
        selected_indexes: selectLatestRunsWithAgentContext(
          runs,
          params.limit,
          agentLaneId,
          lookback,
          neutralSet,
          monitorLookback,
        ),
      };
    }
    default:
      throw new EffectRuntimeRequestError(
        `unsupported operation for runtime.run_context_retention.project: ${operation}`,
      );
  }
}
