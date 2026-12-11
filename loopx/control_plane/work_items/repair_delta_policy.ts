/** Single TypeScript owner for replan repair-delta claim validation and contract construction. */

import { createHash } from "node:crypto";

import { compactPythonWhitespace } from "../coordination/todo_agents.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import type { JsonObject, JsonValue } from "../effect_program.ts";
import { parseTodoTimestampMicros } from "../runtime_timestamp.ts";
import { claimAllowsAgent } from "../todos/agent_scope.ts";
import { planMonitorSchedule } from "../todos/monitor_metadata.ts";
import {
  id as normalizeTodoId,
  ids as normalizeTodoIdList,
  pythonJson,
  readAgent,
  readExcludedAgents,
  readNoFollowup,
  readResume,
  taskClass,
} from "../todos/read_codec.ts";
import { todoDoneResumeTargetId } from "../todos/resume_condition.ts";
import { indexInferredSuccessors } from "../todos/succession.ts";

const schemaVersion = "repair_delta_contract_v0";

const repairDeltaKinds = [
  "effective_action",
  "interaction_contract",
  "runnable_todo_set",
  "user_gate",
  "blocker",
  "successor_or_supersede",
  "capability_gate",
  "monitor_target",
  "active_state_next_action",
  "goal_vision_patch",
  "goal_boundary_projection",
  "no_followup",
  "watch_lane_continuation",
  "exploration_exhausted",
] as const;

const repairDeltaKindSet = new Set<string>(repairDeltaKinds);

const frontierAckKinds = new Set<string>([
  "active_state_next_action",
  "blocker",
  "goal_vision_patch",
  "no_followup",
  "runnable_todo_set",
  "successor_or_supersede",
  "watch_lane_continuation",
  "exploration_exhausted",
]);

const accountableDeltaKinds = new Set<string>([
  "blocker",
  "capability_gate",
  "goal_boundary_projection",
  "goal_vision_patch",
  "no_followup",
  "runnable_todo_set",
  "successor_or_supersede",
  "exploration_exhausted",
]);

const removedContinuationPolicies = new Set<string>(["primary_review", "review_handoff"]);
const validStatuses = new Set<string>(["open", "done", "blocked", "deferred"]);
const openOrBlockedStatuses = new Set<string>(["open", "blocked"]);
const PRIOR_STALL_RUN_WINDOW = 20;

interface StallSnapshot {
  stall_fingerprint: string;
  selected_todo_id: string | null;
  blocker_todo_id: string | null;
  evidence_hash: string;
  runnable_todo_ids: string[];
  direction_signatures: string[];
}

function asObject(value: unknown): JsonObject | null {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? (value as JsonObject)
    : null;
}

function asObjectArray(value: unknown): JsonObject[] {
  if (!Array.isArray(value)) return [];
  const items: JsonObject[] = [];
  for (const entry of value) {
    const obj = asObject(entry);
    if (obj) items.push(obj);
  }
  return items;
}

function textOrEmpty(value: unknown): string {
  return value === null || value === undefined || value === false || value === 0 || value === ""
    ? ""
    : String(value);
}

function normalizeStatus(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const candidate = value.trim().toLowerCase();
  return validStatuses.has(candidate) ? candidate : null;
}

function todoIsDone(item: JsonObject): boolean {
  return item.done === true || normalizeStatus(item.status) === "done";
}

function todoIsOpenOrBlocked(item: JsonObject): boolean {
  const status = normalizeStatus(item.status);
  return status !== null && openOrBlockedStatuses.has(status);
}

function todoItemTaskText(item: JsonObject): string {
  const parts: string[] = [];
  for (const key of ["title", "text"] as const) {
    const raw = textOrEmpty(item[key]);
    if (raw.trim()) parts.push(raw);
  }
  return parts.join(" ");
}

function todoItemTaskClass(item: JsonObject): string {
  const label = todoItemTaskText(item);
  return taskClass({ ...item, text: label });
}

function todoItemAllowsAgent(item: JsonObject, normalizedAgentId: string | null): boolean {
  const removed = typeof item.removed_continuation_policy === "string"
    ? item.removed_continuation_policy.trim().toLowerCase()
    : "";
  if (removed && removedContinuationPolicies.has(removed)) return false;
  return claimAllowsAgent(
    {
      claim: readAgent(item.claimed_by),
      excluded: readExcludedAgents(item.excluded_agents),
    },
    normalizedAgentId,
  );
}

function todoItemIsActionableOpen(item: JsonObject): boolean {
  const guard = asObject(item.goal_acceptance_guard);
  if (guard && guard.allowed === false) return false;
  if (item.done === true) return false;
  const status = normalizeStatus(item.status) ?? "open";
  if (status !== "open") return false;
  if (readResume(item.resume_when)) {
    return item.resume_ready === true;
  }
  return true;
}

function todoItemIsWatchOnlyMonitor(item: JsonObject): boolean {
  if (todoItemTaskClass(item) !== "continuous_monitor") return false;
  const raw = item.watch_only;
  return raw === true || (typeof raw === "string" && raw.trim().toLowerCase() === "true");
}

function parseTimestampMicros(value: unknown): bigint | null {
  if (typeof value !== "string") return null;
  const candidate = value.trim();
  if (!candidate) return null;
  return parseTodoTimestampMicros(candidate);
}

function stableDigest(value: unknown): string {
  const normalized = compactPythonWhitespace(textOrEmpty(value)).toLowerCase();
  return createHash("sha256").update(normalized, "utf8").digest("hex").slice(0, 16);
}

function firstNonEmptyText(...values: unknown[]): string {
  for (const value of values) {
    const raw = textOrEmpty(value);
    if (raw) return raw;
  }
  return "";
}

function todoDirectionSignature(item: JsonObject): string {
  const payload: JsonObject = {
    action_kind: textOrEmpty(item.action_kind).trim(),
    target_key: textOrEmpty(item.target_key).trim(),
    task_domain: textOrEmpty(item.task_domain).trim(),
    text: firstNonEmptyText(item.title, item.text).trim(),
  };
  return stableDigest(pythonJson(payload));
}

export function normalizeRepairDeltaKinds(values: readonly unknown[] | null | undefined): string[] {
  const normalized: string[] = [];
  const seen = new Set<string>();
  for (const raw of values ?? []) {
    const item = String(raw ?? "").trim();
    if (!item) continue;
    if (!repairDeltaKindSet.has(item)) {
      throw new EffectRuntimeRequestError(
        `repair_delta_kind must be one of: ${repairDeltaKinds.join(", ")}`,
      );
    }
    if (seen.has(item)) continue;
    seen.add(item);
    normalized.push(item);
  }
  return normalized;
}

export function repairDeltaKindsHaveFrontierDelta(values: readonly unknown[] | null | undefined): boolean {
  for (const raw of values ?? []) {
    const item = String(raw ?? "").trim();
    if (item && frontierAckKinds.has(item)) return true;
  }
  return false;
}

export function repairDeltaKindsHaveAccountableProgress(
  values: readonly unknown[] | null | undefined,
): boolean {
  for (const raw of values ?? []) {
    const item = String(raw ?? "").trim();
    if (item && accountableDeltaKinds.has(item)) return true;
  }
  return false;
}

function stallSnapshot(
  selectedTodoId: string | null,
  blockers: readonly JsonObject[],
  runnable: readonly JsonObject[],
): StallSnapshot | null {
  if (!blockers.length) return null;
  const normalizedSelectedTodoId = normalizeTodoId(selectedTodoId);
  const causalBlockers = blockers.filter(
    item =>
      normalizeTodoId(item.todo_id) === normalizedSelectedTodoId
      || normalizeTodoId(item.unblocks_todo_id) === normalizedSelectedTodoId,
  );
  const pool = causalBlockers.length ? causalBlockers : blockers;
  let blocker = pool[0];
  let blockerKey = normalizeTodoId(blocker.todo_id) ?? "~";
  for (let i = 1; i < pool.length; i += 1) {
    const candidate = pool[i];
    const key = normalizeTodoId(candidate.todo_id) ?? "~";
    if (key < blockerKey) {
      blocker = candidate;
      blockerKey = key;
    }
  }
  const blockerText = firstNonEmptyText(
    blocker.reason,
    blocker.note,
    blocker.title,
    blocker.text,
  ).trim();
  const explicitHash = textOrEmpty(blocker.result_hash).trim();
  const evidenceHash = explicitHash || stableDigest(firstNonEmptyText(blocker.evidence, blockerText));
  const blockerTodoId = normalizeTodoId(blocker.todo_id);
  const fingerprint = stableDigest(
    pythonJson({
      selected_todo_id: normalizedSelectedTodoId ?? "",
      blocker_todo_id: blockerTodoId ?? "",
      blocker_text: compactPythonWhitespace(blockerText).toLowerCase(),
      evidence_hash: evidenceHash,
    }),
  );
  const runnableTodoIds: string[] = [];
  const signatureSet = new Set<string>();
  for (const item of runnable) {
    const todoId = normalizeTodoId(item.todo_id);
    if (todoId) runnableTodoIds.push(todoId);
    signatureSet.add(todoDirectionSignature(item));
  }
  return {
    stall_fingerprint: fingerprint,
    selected_todo_id: normalizedSelectedTodoId,
    blocker_todo_id: blockerTodoId,
    evidence_hash: evidenceHash,
    runnable_todo_ids: runnableTodoIds,
    direction_signatures: [...signatureSet].sort(),
  };
}

function priorStallSnapshot(
  runs: readonly JsonObject[],
  agentId: string | null,
  fingerprint: string,
): JsonObject | null {
  for (const run of runs.slice(0, PRIOR_STALL_RUN_WINDOW)) {
    if (agentId && textOrEmpty(run.agent_id).trim() !== agentId) continue;
    const ack = asObject(run.autonomous_replan_ack);
    const delta = ack ? asObject(ack.delta_contract) : null;
    if (!delta) continue;
    for (const item of asObjectArray(delta.auto_evidence)) {
      if (item.kind === "blocker" && item.stall_fingerprint === fingerprint) {
        return item;
      }
    }
  }
  return null;
}

function stallReplanContext(
  scoped: readonly JsonObject[],
  selectedTodoId: string | null,
  newestFirstRuns: readonly JsonObject[],
  agentId: string | null,
): {
  runnableItems: JsonObject[];
  blockerItems: JsonObject[];
  stall: StallSnapshot | null;
  priorStall: JsonObject | null;
  newDirectionIds: string[];
} {
  const runnableItems = scoped.filter(
    item => todoItemIsActionableOpen(item) && todoItemTaskClass(item) === "advancement_task",
  );
  const blockerItems = scoped.filter(
    item => todoIsOpenOrBlocked(item) && todoItemTaskClass(item) === "blocker",
  );
  const stall = stallSnapshot(selectedTodoId, blockerItems, runnableItems);
  const priorStall = stall
    ? priorStallSnapshot(newestFirstRuns, agentId, stall.stall_fingerprint)
    : null;
  if (!priorStall) {
    return { runnableItems, blockerItems, stall, priorStall: null, newDirectionIds: [] };
  }
  const previousIds = new Set(
    Array.isArray(priorStall.runnable_todo_ids) ? priorStall.runnable_todo_ids.map(String) : [],
  );
  const previousSignatures = new Set(
    Array.isArray(priorStall.direction_signatures)
      ? priorStall.direction_signatures.map(String)
      : [],
  );
  const newDirectionIds: string[] = [];
  for (const item of runnableItems) {
    const todoId = normalizeTodoId(item.todo_id);
    if (todoId && !previousIds.has(todoId) && !previousSignatures.has(todoDirectionSignature(item))) {
      newDirectionIds.push(todoId);
    }
  }
  return { runnableItems, blockerItems, stall, priorStall, newDirectionIds };
}

function boundedWatchTodoIds(items: readonly JsonObject[], observedMicros: bigint): string[] {
  const todoIds: string[] = [];
  for (const item of items) {
    if (
      normalizeStatus(item.status) !== "open"
      || todoIsDone(item)
      || todoItemTaskClass(item) !== "continuous_monitor"
      || !textOrEmpty(item.target_key).trim()
    ) {
      continue;
    }
    const schedule = planMonitorSchedule("1970-01-01T00:00:00Z", item.cadence ?? null);
    if (schedule.cadence_seconds === null) continue;
    const nextDueMicros = parseTimestampMicros(item.next_due_at);
    if (nextDueMicros === null) continue;
    const expiresText = textOrEmpty(item.expires_at).trim();
    const expiresMicros = parseTimestampMicros(item.expires_at);
    if (expiresText && expiresMicros === null) continue;
    if (expiresMicros !== null && (expiresMicros <= observedMicros || expiresMicros <= nextDueMicros)) {
      continue;
    }
    const resumeWhen = readResume(item.resume_when);
    if (resumeWhen && item.resume_ready === true) continue;
    if (todoItemIsWatchOnlyMonitor(item)) continue;
    if (expiresMicros === null && !resumeWhen) continue;
    const todoId = normalizeTodoId(item.todo_id);
    if (todoId) todoIds.push(todoId);
  }
  return todoIds;
}

function isNonBoolNonNegInt(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value) && value >= 0;
}

function todoSourceProjectionIsComplete(summary: JsonObject | null): boolean {
  if (!summary) return false;
  const items = summary.items;
  const proof = summary.source_proof;
  const { total_count: totalCount, open_count: openCount, done_count: doneCount, deferred_count: deferredCount } = summary;
  if (
    !isNonBoolNonNegInt(totalCount)
    || !isNonBoolNonNegInt(openCount)
    || !isNonBoolNonNegInt(doneCount)
    || !isNonBoolNonNegInt(deferredCount)
  ) {
    return false;
  }
  const proofObj = proof === null || proof === undefined ? null : asObject(proof);
  const validProof = proof === null || proof === undefined
    ? true
    : Boolean(
      proofObj
      && proofObj.schema_version === "todo_source_proof_v0"
      && proofObj.role === "agent"
      && proofObj.item_count === totalCount
      && proofObj.derived === true,
    );
  return Boolean(
    summary.schema_version === "todo_summary_v0"
    && Array.isArray(items)
    && totalCount === openCount + doneCount
    && deferredCount <= openCount
    && items.length === totalCount
    && validProof
    && summary.source_section === "Agent Todo",
  );
}

function scopedNoFollowupTodoIds(summary: JsonObject | null, items: readonly JsonObject[]): string[] {
  if (!todoSourceProjectionIsComplete(summary)) return [];
  let latest: { item: JsonObject; todoId: string; ts: bigint | null; idx: number } | null = null;
  for (const item of items) {
    if (!todoIsDone(item)) continue;
    const todoId = normalizeTodoId(item.todo_id);
    if (!todoId) continue;
    const ts = parseTimestampMicros(item.completed_at ?? item.updated_at);
    const rawIdx = item.index;
    const idx = typeof rawIdx === "number" && Number.isInteger(rawIdx) ? rawIdx : -1;
    if (
      latest === null
      || (ts !== null && (latest.ts === null || ts > latest.ts || (ts === latest.ts && idx > latest.idx)))
      || (ts === null && latest.ts === null && idx > latest.idx)
    ) {
      latest = { item, todoId, ts, idx };
    }
  }
  if (!latest) return [];
  if (readNoFollowup(latest.item.no_followup) !== true) return [];
  if (latest.item.route_continuation_replan_required === true) return [];
  return [latest.todoId];
}

function successorTransitionTodoIds(
  items: readonly JsonObject[],
  normalizedAgentId: string | null,
  newDirectionSet: ReadonlySet<string> | null,
): string[] {
  const byId = new Map<string, JsonObject>();
  const rows: { id: string | null; advancement: boolean; unblocks: string | null; resumes: string | null }[] = [];
  for (const item of items) {
    const todoId = normalizeTodoId(item.todo_id);
    if (todoId) byId.set(todoId, item);
    rows.push({
      id: todoId,
      advancement: todoItemTaskClass(item) === "advancement_task",
      unblocks: normalizeTodoId(item.unblocks_todo_id),
      resumes: todoDoneResumeTargetId(readResume(item.resume_when) ?? ""),
    });
  }
  const inferred = indexInferredSuccessors(rows);
  const evidenceIds: string[] = [];
  for (const source of items) {
    const sourceId = normalizeTodoId(source.todo_id);
    if (!sourceId || !todoIsDone(source)) continue;
    const declared = [
      ...normalizeTodoIdList(source.successor_todo_ids),
      ...(normalizeTodoId(source.superseded_by) ? [normalizeTodoId(source.superseded_by)!] : []),
    ];
    const resolvedDeclared = declared.filter(target => target !== sourceId && byId.has(target));
    const successorIds = [...new Set([...resolvedDeclared, ...(inferred.get(sourceId) ?? [])])];
    for (const successorId of successorIds) {
      if (newDirectionSet && !newDirectionSet.has(successorId)) continue;
      const successor = byId.get(successorId);
      if (
        !successor
        || !todoItemAllowsAgent(successor, normalizedAgentId)
        || !todoItemIsActionableOpen(successor)
        || todoItemTaskClass(successor) !== "advancement_task"
      ) {
        continue;
      }
      for (const todoId of [sourceId, successorId]) {
        if (!evidenceIds.includes(todoId)) evidenceIds.push(todoId);
      }
    }
  }
  return evidenceIds;
}

export function validateRepairDeltaClaims(
  values: readonly unknown[],
  opts: {
    agentTodoSummary: JsonObject | null;
    agentId: string | null;
    advancementPolicy: string;
    nextActionChanged: boolean;
    visionPatchWritten: boolean;
    observedAtMicros: bigint;
    selectedTodoId?: string | null;
    newestFirstRuns?: readonly JsonObject[];
  },
): { accepted: string[]; evidence: JsonObject[]; rejected: { kind: string; reason: string }[] } {
  const items = opts.agentTodoSummary ? asObjectArray(opts.agentTodoSummary.items) : [];
  const normalizedAgentId = readAgent(opts.agentId);
  const scoped = items.filter(item => todoItemAllowsAgent(item, normalizedAgentId));
  const runnableIds = scoped
    .filter(item => todoItemIsActionableOpen(item) && todoItemTaskClass(item) === "advancement_task")
    .map(item => normalizeTodoId(item.todo_id))
    .filter((id): id is string => id !== null);
  const blockerIds = scoped
    .filter(item => todoIsOpenOrBlocked(item) && todoItemTaskClass(item) === "blocker")
    .map(item => normalizeTodoId(item.todo_id))
    .filter((id): id is string => id !== null);

  const { blockerItems, stall, priorStall, newDirectionIds } = stallReplanContext(
    scoped,
    opts.selectedTodoId ?? null,
    opts.newestFirstRuns ?? [],
    normalizedAgentId,
  );
  const newDirectionSet = priorStall ? new Set<string>(newDirectionIds) : null;
  const boundedWatchIds = boundedWatchTodoIds(scoped, opts.observedAtMicros);
  const successorTransitionIds = successorTransitionTodoIds(items, normalizedAgentId, newDirectionSet);
  const noFollowupIds = scopedNoFollowupTodoIds(opts.agentTodoSummary, scoped);

  const accepted: string[] = [];
  const evidence: JsonObject[] = [];
  const rejected: { kind: string; reason: string }[] = [];
  const seenKinds = new Set<string>();

  for (const rawKind of values) {
    const kind = String(rawKind ?? "").trim();
    if (!kind || !repairDeltaKindSet.has(kind)) {
      rejected.push({ kind: kind || String(rawKind ?? ""), reason: "unknown repair_delta_kind" });
      continue;
    }
    if (seenKinds.has(kind)) continue;
    seenKinds.add(kind);

    if (!frontierAckKinds.has(kind)) {
      accepted.push(kind);
      continue;
    }

    let reason = "";
    let todoIds: string[] = [];
    if (kind === "runnable_todo_set") {
      todoIds = priorStall ? newDirectionIds : runnableIds;
      reason = priorStall
        ? "repeated stall requires a new runnable todo with a different direction"
        : "no scoped open advancement todo exists";
    } else if (kind === "blocker") {
      todoIds = priorStall ? [] : blockerIds;
      reason = priorStall
        ? "repeated stall fingerprint cannot close replan; create a new runnable direction or record exploration_exhausted with coverage evidence"
        : "no scoped open blocker todo exists";
    } else if (kind === "exploration_exhausted") {
      todoIds = blockerItems
        .filter(
          item =>
            textOrEmpty(item.action_kind).trim() === "exploration_exhausted"
            && textOrEmpty(item.evidence).trim().length > 0,
        )
        .map(item => normalizeTodoId(item.todo_id))
        .filter((id): id is string => id !== null);
      reason = "exploration_exhausted requires a scoped blocker todo with action_kind=exploration_exhausted and coverage evidence";
    } else if (kind === "watch_lane_continuation") {
      if (opts.advancementPolicy === "repeat_until_closed") {
        todoIds = [];
        reason = "repeat_until_closed vision requires advancement";
      } else {
        todoIds = boundedWatchIds;
        reason =
          "no scoped monitor has a valid target, cadence, next due, and unexpired expiry or unresolved resume condition; watch_only monitors are liveness-only and cannot close replan";
      }
    } else if (kind === "successor_or_supersede") {
      todoIds = successorTransitionIds;
      reason = priorStall
        ? "repeated stall requires a newly linked successor with a different direction"
        : "no completed todo links a scoped open advancement successor";
    } else if (kind === "no_followup") {
      todoIds = noFollowupIds;
      reason = "no scoped completed todo has a validated local no-follow-up closure";
    } else if (kind === "active_state_next_action") {
      if (opts.nextActionChanged) accepted.push(kind);
      else rejected.push({ kind, reason: "active-state Next Action did not change" });
      continue;
    } else if (kind === "goal_vision_patch") {
      if (opts.visionPatchWritten) accepted.push(kind);
      else rejected.push({ kind, reason: "no vision patch was written" });
      continue;
    } else {
      rejected.push({ kind, reason: "frontier delta kind has no evidence resolver" });
      continue;
    }

    if (todoIds.length) {
      accepted.push(kind);
      const entry: JsonObject = {
        kind,
        source: "active_state_agent_todos",
        todo_ids: todoIds,
      };
      if (kind === "blocker" && stall) {
        Object.assign(entry, stall);
      }
      if ((kind === "runnable_todo_set" || kind === "successor_or_supersede") && priorStall) {
        entry.resolves_stall_fingerprint = priorStall.stall_fingerprint ?? null;
      }
      evidence.push(entry);
    } else {
      rejected.push({ kind, reason });
    }
  }
  return { accepted, evidence, rejected };
}

export function buildRepairDeltaContract(params: {
  requestedDeltaKinds: readonly unknown[];
  activeStateNextActionUpdate: JsonObject | null;
  agentVision: JsonObject | null;
  existingAgentVision: JsonObject | null;
  agentTodoSummary: JsonObject | null;
  agentId: string | null;
  dryRun: boolean;
  observedAtMicros: bigint;
  selectedTodoId?: string | null;
  newestFirstRuns?: readonly JsonObject[];
}): JsonObject {
  const update = params.activeStateNextActionUpdate ?? {};
  const effectiveVision = params.agentVision ?? params.existingAgentVision ?? {};
  const visionPatch = asObject(effectiveVision.vision_patch) ?? {};
  const visionPatchWritten = params.agentVision !== null && Object.keys(params.agentVision).length > 0;
  const { accepted, evidence, rejected } = validateRepairDeltaClaims(params.requestedDeltaKinds, {
    agentTodoSummary: params.agentTodoSummary,
    agentId: params.agentId,
    advancementPolicy: textOrEmpty(visionPatch.advancement_policy).trim(),
    nextActionChanged: Boolean(update.would_update),
    visionPatchWritten,
    observedAtMicros: params.observedAtMicros,
    selectedTodoId: params.selectedTodoId ?? null,
    newestFirstRuns: params.newestFirstRuns ?? [],
  });

  if (update.updated === true) {
    if (!accepted.includes("active_state_next_action")) accepted.push("active_state_next_action");
    evidence.push({
      kind: "active_state_next_action",
      source: "refresh_state_next_action_update",
      updated: true,
    });
  } else if (update.would_update === true) {
    evidence.push({
      kind: "active_state_next_action",
      source: "refresh_state_next_action_update",
      would_update: true,
      dry_run: params.dryRun,
    });
  }

  if (visionPatchWritten && params.agentVision) {
    if (!accepted.includes("goal_vision_patch")) accepted.push("goal_vision_patch");
    const budget = asObject(params.agentVision.vision_budget);
    evidence.push({
      kind: "goal_vision_patch",
      source: "refresh_state_agent_vision",
      state: (params.agentVision.state ?? null) as JsonValue,
      agent_id: (params.agentVision.agent_id ?? null) as JsonValue,
      budget_status: (budget?.status ?? null) as JsonValue,
    });
  }

  const contract: JsonObject = {
    schema_version: schemaVersion,
    required: true,
    delta_present: repairDeltaKindsHaveFrontierDelta(accepted),
    delta_kinds: accepted,
    auto_evidence: evidence,
    accepted_without_delta: false,
  };
  if (rejected.length) contract.rejected_claims = rejected;
  return contract;
}

function resolveObservedMicros(raw: unknown): bigint {
  if (raw === null || raw === undefined) return BigInt(Date.now()) * 1000n;
  const parsed = parseTimestampMicros(raw);
  if (parsed === null) {
    throw new EffectRuntimeRequestError("observed_at must be an ISO timestamp");
  }
  return parsed;
}

export function evaluateRepairDelta(params: JsonObject): JsonObject {
  const operation = typeof params.operation === "string" ? params.operation : "";
  if (operation === "validate") {
    const values = Array.isArray(params.values) ? params.values : [];
    const { accepted, evidence, rejected } = validateRepairDeltaClaims(values, {
      agentTodoSummary: asObject(params.agent_todo_summary),
      agentId: typeof params.agent_id === "string" ? params.agent_id : null,
      advancementPolicy: textOrEmpty(params.advancement_policy).trim(),
      nextActionChanged: Boolean(params.next_action_changed),
      visionPatchWritten: Boolean(params.vision_patch_written),
      observedAtMicros: resolveObservedMicros(params.observed_at),
      selectedTodoId: typeof params.selected_todo_id === "string" ? params.selected_todo_id : null,
      newestFirstRuns: asObjectArray(params.newest_first_runs),
    });
    return { accepted, evidence, rejected };
  }
  if (operation === "build") {
    const requested = Array.isArray(params.requested_delta_kinds) ? params.requested_delta_kinds : [];
    return buildRepairDeltaContract({
      requestedDeltaKinds: requested,
      activeStateNextActionUpdate: asObject(params.active_state_next_action_update),
      agentVision: asObject(params.agent_vision),
      existingAgentVision: asObject(params.existing_agent_vision),
      agentTodoSummary: asObject(params.agent_todo_summary),
      agentId: typeof params.agent_id === "string" ? params.agent_id : null,
      dryRun: Boolean(params.dry_run),
      observedAtMicros: resolveObservedMicros(params.observed_at),
      selectedTodoId: typeof params.selected_todo_id === "string" ? params.selected_todo_id : null,
      newestFirstRuns: asObjectArray(params.newest_first_runs),
    });
  }
  throw new EffectRuntimeRequestError(`unsupported repair_delta operation: ${operation}`);
}
