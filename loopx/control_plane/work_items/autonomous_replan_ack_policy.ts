/**
 * Canonical TypeScript single authority for autonomous replan ACK normalization,
 * trigger-checkpoint binding, candidate lookup, frontier identity resolution,
 * microsecond-accurate frontier timestamp comparison, and lookback projection.
 */

import type { JsonObject } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { requireJsonObject, requireNonEmptyString } from "../runtime_decode.ts";
import { parseTodoTimestampMicros } from "../runtime_timestamp.ts";
import { FRESH_PATH_DISPOSITIONS } from "./replan_semantics.ts";

const materialRunWindow = 6;
const maxCompactAutoEvidence = 6;
const compactSemanticDeltaFields: readonly string[] = [
  "schema_version",
  "accepted",
  "outcomes",
  "satisfying_outcomes",
  "required_any_of",
  "trigger_kinds",
  "trigger_checkpoints",
  "obligation_id",
  "successor_todo_id",
  "successor_origin_obligation_id",
  "successor_binding",
  "observation_fingerprint",
  "reason",
];

function isJsonObject(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function bindingText(value: unknown): string {
  if (!value) return "";
  return String(value).trim();
}

function acceptedSemanticDelta(ack: unknown): JsonObject | null {
  if (!isJsonObject(ack) || ack.recorded !== true) {
    return null;
  }
  const semanticDelta = ack.semantic_delta;
  if (!isJsonObject(semanticDelta) || semanticDelta.accepted !== true) {
    return null;
  }
  return semanticDelta;
}

export function ackBindsTriggerCheckpoints(ack: unknown): boolean {
  if (!isJsonObject(ack) || !isJsonObject(ack.semantic_delta)) {
    return false;
  }
  const checkpoints = ack.semantic_delta.trigger_checkpoints;
  if (!Array.isArray(checkpoints)) {
    return false;
  }
  return checkpoints.some(
    (cp) =>
      isJsonObject(cp) &&
      bindingText(cp.kind).length > 0 &&
      bindingText(cp.frontier_revision).length > 0,
  );
}

export function watchLaneContinuationTodoIds(deltaContract: unknown): string[] {
  if (!isJsonObject(deltaContract)) {
    return [];
  }
  const autoEvidence = deltaContract.auto_evidence;
  if (!Array.isArray(autoEvidence)) {
    return [];
  }
  const todoIds: string[] = [];
  const seen = new Set<string>();
  for (const item of autoEvidence) {
    if (!isJsonObject(item) || item.kind !== "watch_lane_continuation") {
      continue;
    }
    const rawTodoIds = item.todo_ids;
    if (!Array.isArray(rawTodoIds)) {
      continue;
    }
    for (const rawTodoId of rawTodoIds) {
      const todoId = bindingText(rawTodoId);
      if (todoId && !seen.has(todoId)) {
        seen.add(todoId);
        todoIds.push(todoId);
      }
    }
  }
  return todoIds;
}

export function compactAutonomousReplanAck(run: unknown): JsonObject | null {
  if (!isJsonObject(run)) {
    return null;
  }
  const rawAck = run.autonomous_replan_ack;
  const semanticDelta = acceptedSemanticDelta(rawAck);
  if (semanticDelta === null || !isJsonObject(rawAck)) {
    return null;
  }

  const projectedDelta: JsonObject = {};
  for (const field of compactSemanticDeltaFields) {
    const val = semanticDelta[field];
    if (val !== undefined && val !== null) {
      projectedDelta[field] = val;
    }
  }

  const result: JsonObject = {
    schema_version: rawAck.schema_version ?? null,
    recorded: true,
    source: rawAck.source ?? null,
    semantic_delta: projectedDelta,
  };

  const outcomes = semanticDelta.outcomes;
  if (Array.isArray(outcomes) && outcomes.includes("fresh_vision_path_outcome")) {
    const agentVision = isJsonObject(run.agent_vision) ? run.agent_vision : {};
    const pathDelta = isJsonObject(agentVision.path_delta) ? agentVision.path_delta : {};
    const pathDisposition = bindingText(pathDelta.outcome);
    if (FRESH_PATH_DISPOSITIONS.has(pathDisposition)) {
      result.path_disposition = pathDisposition;
    }
  }

  if (isJsonObject(rawAck.delta_contract)) {
    const dc = rawAck.delta_contract;
    const rawKinds = Array.isArray(dc.delta_kinds) ? dc.delta_kinds : [];
    const deltaKinds: string[] = [];
    for (const item of rawKinds) {
      if (bindingText(item)) {
        deltaKinds.push(String(item));
      }
    }
    const rawEvidence = Array.isArray(dc.auto_evidence) ? dc.auto_evidence : [];
    const autoEvidence: JsonObject[] = [];
    for (const item of rawEvidence) {
      if (isJsonObject(item)) {
        autoEvidence.push({ ...item });
        if (autoEvidence.length >= maxCompactAutoEvidence) {
          break;
        }
      }
    }
    result.delta_contract = {
      schema_version: dc.schema_version ?? null,
      delta_present: Boolean(dc.delta_present),
      delta_kinds: deltaKinds,
      auto_evidence: autoEvidence,
    };
  }

  for (const [key, source] of [
    ["goal_id", run],
    ["agent_id", run],
    ["turn_instance_id", run],
    ["frontier_identity", rawAck],
    ["generated_at", run],
  ] as const) {
    const text = bindingText(source[key]);
    if (text) {
      result[key] = text;
    }
  }

  const todoSource = Object.hasOwn(run, "todo_source") ? run.todo_source : rawAck.todo_source;
  if (isJsonObject(todoSource)) {
    result.todo_source = { ...todoSource };
  }
  return result;
}

export function candidatesForObligation(
  newestFirstRuns: unknown,
  goalId: unknown,
  agentId: unknown,
  obligationId: unknown,
  limit: unknown,
): JsonObject[] {
  const safeGoalId = bindingText(goalId);
  const safeAgentId = bindingText(agentId);
  const safeObligationId = bindingText(obligationId);
  if (
    !safeGoalId ||
    !safeAgentId ||
    !safeObligationId ||
    typeof limit !== "number" ||
    !Number.isFinite(limit) ||
    limit <= 0
  ) {
    return [];
  }
  const cappedLimit = Math.trunc(limit);
  const runs = Array.isArray(newestFirstRuns) ? newestFirstRuns : [];
  const candidates: JsonObject[] = [];
  const seen = new Set<string>();

  for (const run of runs) {
    const compact = compactAutonomousReplanAck(run);
    if (compact === null) continue;
    const semanticDelta = compact.semantic_delta;
    if (!isJsonObject(semanticDelta)) continue;
    if (
      compact.goal_id !== safeGoalId ||
      compact.agent_id !== safeAgentId ||
      semanticDelta.obligation_id !== safeObligationId
    ) {
      continue;
    }
    const dedupKey = JSON.stringify([
      bindingText(compact.turn_instance_id),
      bindingText(compact.generated_at),
      safeObligationId,
    ]);
    if (seen.has(dedupKey)) continue;
    seen.add(dedupKey);
    candidates.push(compact);
    if (candidates.length >= cappedLimit) {
      break;
    }
  }
  return candidates;
}

export function latestMonitorFrontierIdentity(
  latestRuns: unknown,
  agentId: unknown,
  includeGenericWatch: boolean,
  watchTodoIds: unknown,
): string | null {
  const normalizedAgentId = bindingText(agentId);
  const uniqueWatchTodoIds = new Set<string>();
  if (Array.isArray(watchTodoIds)) {
    for (const todoId of watchTodoIds) {
      const stripped = bindingText(todoId);
      if (stripped) {
        uniqueWatchTodoIds.add(stripped);
      }
    }
  }
  const evidenceLinkedWatch = includeGenericWatch && uniqueWatchTodoIds.size === 1;
  let interveningMaterialRuns = 0;
  const runs = Array.isArray(latestRuns) ? latestRuns : [];

  for (const run of runs) {
    if (!isJsonObject(run)) continue;
    const target = isJsonObject(run.monitor_target) ? run.monitor_target : {};
    if (normalizedAgentId) {
      const runAgentId = bindingText(run.agent_id);
      const targetAgentId = bindingText(target.agent_id);
      if (runAgentId && targetAgentId && runAgentId !== targetAgentId) {
        if (normalizedAgentId === runAgentId || normalizedAgentId === targetAgentId) {
          return null;
        }
        continue;
      }
      const attributedAgentId = runAgentId || targetAgentId;
      if (!attributedAgentId) {
        return null;
      }
      if (attributedAgentId !== normalizedAgentId) {
        continue;
      }
    }
    const classification = bindingText(run.classification);
    if (classification !== "quota_monitor_poll") {
      if (evidenceLinkedWatch) {
        interveningMaterialRuns += 1;
        if (interveningMaterialRuns >= materialRunWindow) {
          return null;
        }
        continue;
      }
      return null;
    }
    if (target.monitor_mode !== "blocked_successor_wait_without_material_transition") {
      if (
        !(
          includeGenericWatch &&
          target.monitor_mode === "monitor_quiet_until_material_transition"
        )
      ) {
        continue;
      }
      return bindingText(target.target_id) || null;
    }
    if (interveningMaterialRuns > 0) {
      return null;
    }
    return bindingText(target.frontier_identity) || null;
  }
  return null;
}

function parseMicros(raw: unknown): bigint | null {
  if (typeof raw !== "string") return null;
  const trimmed = raw.trim();
  if (!trimmed) return null;
  return parseTodoTimestampMicros(trimmed);
}

export function ackMatchesFrontier(ack: unknown, obligation: unknown): boolean {
  if (!isJsonObject(obligation)) {
    return true;
  }
  const frontierIdentity = bindingText(obligation.frontier_identity);
  if (!frontierIdentity) {
    return true;
  }
  if (!isJsonObject(ack)) {
    return false;
  }
  if (bindingText(ack.frontier_identity) !== frontierIdentity) {
    return false;
  }
  const ackGeneratedAt = parseMicros(ack.generated_at || ack.recorded_at);
  const rawTriggers = Array.isArray(obligation.triggers) ? obligation.triggers : [];
  let maxTriggerMicros: bigint | null = null;
  for (const trigger of rawTriggers) {
    if (!isJsonObject(trigger)) continue;
    const parsed = parseMicros(trigger.latest_generated_at || trigger.generated_at);
    if (parsed !== null && (maxTriggerMicros === null || parsed > maxTriggerMicros)) {
      maxTriggerMicros = parsed;
    }
  }
  if (ackGeneratedAt !== null && maxTriggerMicros !== null) {
    return ackGeneratedAt >= maxTriggerMicros;
  }
  return true;
}

export function ackMatchesAgent(ack: unknown, agentId: unknown): boolean {
  if (!isJsonObject(ack)) {
    return false;
  }
  const normalizedAgentId = bindingText(agentId);
  if (!normalizedAgentId) {
    return true;
  }
  const ackAgentId = bindingText(ack.agent_id);
  return ackAgentId.length > 0 && ackAgentId === normalizedAgentId;
}

export function latestAckForProjection(
  latestRuns: unknown,
  neutralClassifications: unknown,
): JsonObject | null {
  const neutralSet = new Set<string>(
    Array.isArray(neutralClassifications)
      ? neutralClassifications.filter((item): item is string => typeof item === "string")
      : [],
  );
  const runs = Array.isArray(latestRuns) ? latestRuns : [];
  let materialRunCount = 0;
  let windowExpired = false;

  for (const run of runs) {
    if (!isJsonObject(run)) continue;
    const replanAck = compactAutonomousReplanAck(run);
    if (replanAck !== null) {
      if (!windowExpired || ackBindsTriggerCheckpoints(replanAck)) {
        return replanAck;
      }
      return null;
    }
    const classification = bindingText(run.classification);
    if (!classification || neutralSet.has(classification) || classification === "quota_monitor_poll") {
      continue;
    }
    materialRunCount += 1;
    if (materialRunCount >= materialRunWindow) {
      windowExpired = true;
    }
  }
  return null;
}

export function evaluateAutonomousReplanAckPolicy(value: unknown): JsonObject {
  const request = requireJsonObject(value, "work_item.autonomous_replan_ack.evaluate params");
  const operation = requireNonEmptyString(request.operation, "operation");

  if (operation === "ack_binds_trigger_checkpoints") {
    return { binds: ackBindsTriggerCheckpoints(request.ack) };
  }
  if (operation === "watch_lane_continuation_todo_ids") {
    return { todo_ids: watchLaneContinuationTodoIds(request.delta_contract) };
  }
  if (operation === "compact_ack") {
    return { ack: compactAutonomousReplanAck(request.run) };
  }
  if (operation === "candidates_for_obligation") {
    return {
      candidates: candidatesForObligation(
        request.newest_first_runs,
        request.goal_id,
        request.agent_id,
        request.obligation_id,
        request.limit,
      ),
    };
  }
  if (operation === "latest_monitor_frontier_identity") {
    return {
      frontier_identity: latestMonitorFrontierIdentity(
        request.latest_runs,
        request.agent_id,
        request.include_generic_watch === true,
        request.watch_todo_ids,
      ),
    };
  }
  if (operation === "matches_frontier") {
    return { matches: ackMatchesFrontier(request.ack, request.obligation) };
  }
  if (operation === "matches_agent") {
    return { matches: ackMatchesAgent(request.ack, request.agent_id) };
  }
  if (operation === "latest_for_projection") {
    return {
      ack: latestAckForProjection(request.latest_runs, request.neutral_classifications),
    };
  }

  throw new EffectRuntimeRequestError(
    `unsupported autonomous_replan_ack operation: ${operation}`,
  );
}
