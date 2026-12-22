/**
 * Canonical TypeScript single authority for autonomous replan trigger
 * summarization, novelty policy, deterministic obligation identity, and CLI
 * settlement action projection.
 */

import { createHash } from "node:crypto";

import type { JsonObject, JsonValue } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import {
  optionalNonEmptyString,
  requireBoolean,
  requireJsonObject,
  requireNonEmptyString,
} from "../runtime_decode.ts";
import { projectReplanSemantics } from "./replan_semantics.ts";
import {
  TODO_LIFECYCLE_REENTRY_REQUEST_SCHEMA,
  projectTodoLifecycleSettlementReentry,
} from "./replan_settlement.ts";

const externalProgressReviewTriggerKind = "external_progress_review_drift";
const lifecycleResolutionMode = "todo_lifecycle_settlement";
const noveltyPolicySchema = "replan_evidence_delivery_policy_v0";
const noveltyGuidance =
  " Use the host-projected coverage ledger and produce a typed semantic delta; " +
  "repeated observations cannot close replan.";
const noveltyMarker = "host-projected coverage ledger";

const deadMonitorKinds = new Set([
  "dead_monitor_repeat",
  "monitor_no_change_streak",
]);
const stallLoopKinds = new Set([
  "no_progress_streak",
  "repeated_action_loop",
]);
const periodicReviewKinds = new Set([
  "periodic_review",
  "periodic_review_due",
]);
const legacyRevisionKinds = new Set([
  "goal_acceptance_stale",
  "goal_acceptance_unbound",
]);

const baseIdentityKeys: readonly string[] = [
  "frontier_identity",
  "frontier_revision",
  "monitor_target_id",
  "progress_fingerprint",
  "agent_id",
];

const todoIdPattern = /^todo_[a-z0-9_-]{3,64}$/;
const replanObligationIdPattern = /^replan-[a-f0-9]{16}$/;

function isJsonObject(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function asObjectOrEmpty(value: unknown): JsonObject {
  return isJsonObject(value) ? value : {};
}

function normalizeTodoId(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const candidate = value.trim().toLowerCase();
  return todoIdPattern.test(candidate) ? candidate : null;
}

export function normalizeReplanObligationId(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const candidate = value.trim();
  return replanObligationIdPattern.test(candidate) ? candidate : null;
}

function safeNonNegativeRunCount(raw: unknown): number {
  if (typeof raw === "number") {
    return Number.isFinite(raw) && raw !== 0 ? Math.trunc(raw) : 0;
  }
  if (typeof raw === "string") {
    const trimmed = raw.trim();
    if (!trimmed) return 0;
    if (/^[+-]?\d+$/.test(trimmed)) {
      const parsed = Number.parseInt(trimmed, 10);
      return Number.isSafeInteger(parsed) ? parsed : 0;
    }
  }
  return 0;
}

function pythonEscapeAsciiString(value: string): string {
  return JSON.stringify(value).replace(
    /[\u007f-\uffff]/g,
    (ch) => `\\u${ch.charCodeAt(0).toString(16).padStart(4, "0")}`,
  );
}

/** Match Python `json.dumps(value, sort_keys=True, ensure_ascii=True, default=str)`. */
export function pythonCanonicalJsonDumps(value: unknown): string {
  if (value === null) return "null";
  if (typeof value === "boolean") return value ? "true" : "false";
  if (typeof value === "number") {
    return Number.isFinite(value) ? JSON.stringify(value) : String(value);
  }
  if (typeof value === "string") {
    return pythonEscapeAsciiString(value);
  }
  if (Array.isArray(value)) {
    return `[${value.map((item) => pythonCanonicalJsonDumps(item)).join(", ")}]`;
  }
  if (isJsonObject(value)) {
    const keys = Object.keys(value).sort((a, b) =>
      Buffer.compare(Buffer.from(a, "utf8"), Buffer.from(b, "utf8")),
    );
    if (keys.length === 0) return "{}";
    const parts = keys.map(
      (key) =>
        `${pythonEscapeAsciiString(key)}: ${pythonCanonicalJsonDumps(value[key])}`,
    );
    return `{${parts.join(", ")}}`;
  }
  return pythonEscapeAsciiString(String(value));
}

function obligationDigest(identityPayload: JsonObject): string {
  const encoded = pythonCanonicalJsonDumps(identityPayload);
  return `replan-${createHash("sha256").update(encoded, "utf8").digest("hex").slice(0, 16)}`;
}

export interface TriggerEvidenceSummary extends JsonObject {
  dead_monitor: JsonObject | null;
  blocked_successor: JsonObject | null;
  review: JsonObject | null;
  typed_progress: JsonObject | null;
  has_agent_attribution: boolean;
  has_stall_loop: boolean;
  has_periodic_review: boolean;
  agent_ids: string[];
}

export function summarizeTriggerEvidence(evidence: unknown): TriggerEvidenceSummary {
  if (!Array.isArray(evidence)) {
    throw new EffectRuntimeRequestError("evidence must be an array");
  }
  let deadMonitor: JsonObject | null = null;
  let blockedSuccessor: JsonObject | null = null;
  let review: JsonObject | null = null;
  let typedProgress: JsonObject | null = null;
  let hasAgentAttribution = false;
  let hasStallLoop = false;
  let hasPeriodicReview = false;
  const agentIds: string[] = [];
  const seenAgentIds = new Set<string>();

  for (let idx = 0; idx < evidence.length; idx += 1) {
    const item = requireJsonObject(evidence[idx], `evidence[${idx}]`);
    const kind = item.kind;
    if (deadMonitor === null && typeof kind === "string" && deadMonitorKinds.has(kind)) {
      deadMonitor = item;
    }
    if (blockedSuccessor === null && kind === "blocked_successor_no_progress_repeat") {
      blockedSuccessor = item;
    }
    if (review === null && kind === externalProgressReviewTriggerKind) {
      review = item;
    }
    if (
      typedProgress === null &&
      kind === "typed_progress_repeat" &&
      isJsonObject(item.progress_baseline)
    ) {
      typedProgress = item;
    }
    if (Object.hasOwn(item, "agent_id")) {
      hasAgentAttribution = true;
      const agentText = String(item.agent_id ?? "").trim();
      if (agentText && !seenAgentIds.has(agentText)) {
        seenAgentIds.add(agentText);
        agentIds.push(agentText);
      }
    }
    if (typeof kind === "string" && stallLoopKinds.has(kind)) {
      hasStallLoop = true;
    }
    if (typeof kind === "string" && periodicReviewKinds.has(kind)) {
      hasPeriodicReview = true;
    }
  }

  return {
    dead_monitor: deadMonitor,
    blocked_successor: blockedSuccessor,
    review,
    typed_progress: typedProgress,
    has_agent_attribution: hasAgentAttribution,
    has_stall_loop: hasStallLoop,
    has_periodic_review: hasPeriodicReview,
    agent_ids: agentIds,
  };
}

function parseSummaryObject(value: unknown): TriggerEvidenceSummary {
  const raw = requireJsonObject(value, "summary");
  const rawAgentIds = Array.isArray(raw.agent_ids) ? raw.agent_ids : [];
  const agentIds = rawAgentIds
    .map((entry) => String(entry ?? "").trim())
    .filter((entry) => entry.length > 0);
  return {
    dead_monitor: isJsonObject(raw.dead_monitor) ? raw.dead_monitor : null,
    blocked_successor: isJsonObject(raw.blocked_successor) ? raw.blocked_successor : null,
    review: isJsonObject(raw.review) ? raw.review : null,
    typed_progress: isJsonObject(raw.typed_progress) ? raw.typed_progress : null,
    has_agent_attribution: raw.has_agent_attribution === true,
    has_stall_loop: raw.has_stall_loop === true,
    has_periodic_review: raw.has_periodic_review === true,
    agent_ids: agentIds,
  };
}

export function todoActionsForSummary(
  summary: TriggerEvidenceSummary,
  firstOpenText: string | null,
  firstOpenPriority: JsonValue | null,
): JsonObject[] {
  const todoActions: JsonObject[] = [];
  if (firstOpenText) {
    const action: JsonObject = {
      action: "split",
      role: "agent",
      text: firstOpenText,
    };
    if (firstOpenPriority !== null && firstOpenPriority !== undefined && firstOpenPriority !== "") {
      action.priority = firstOpenPriority;
    }
    todoActions.push(action);
  }

  if (summary.blocked_successor !== null) {
    todoActions.push({
      action: "add",
      role: "agent",
      priority: "P1",
      text:
        "discover and promote one safe in-scope evidence-backed successor; " +
        "otherwise record a new evidence-backed blocker or bounded terminal",
    });
  } else if (summary.dead_monitor !== null) {
    todoActions.push({
      action: "add",
      role: "agent",
      priority: "P1",
      text:
        "resolve the repeated monitor target with watch-lane expiry, " +
        "a concrete blocker, todo supersede, or successor runnable todo",
    });
  } else if (summary.review !== null) {
    todoActions.push({
      action: "add",
      role: "agent",
      priority: "P1",
      text:
        "select a slice whose next change serves a named acceptance " +
        "criterion or adds evidence about it, or record with evidence why " +
        "the current slice is a necessary prerequisite or why the plan " +
        "stands; renamed, reordered or restated material and self-declared " +
        "advancement are not progress",
    });
  } else {
    todoActions.push({
      action: "add",
      role: "agent",
      priority: "P1",
      text:
        "write a compact replan record naming trigger, selected next slice, " +
        "validation command, and stop condition",
    });
  }

  if (summary.has_stall_loop) {
    todoActions.push({
      action: "retire",
      role: "agent",
      priority: "P2",
      text:
        "retire or downgrade stale monitor-only next actions after the " +
        "executable replan is selected",
    });
  }
  if (summary.has_periodic_review) {
    todoActions.push({
      action: "ask_decision",
      role: "user",
      priority: "P2",
      text:
        "ask the operator only if the review changes authorized goal scope, " +
        "public claims, resource budget, or protected scope",
    });
  }
  return todoActions.slice(0, 3);
}

export function recommendedActionForSummary(summary: TriggerEvidenceSummary): string {
  if (summary.blocked_successor !== null) {
    return (
      "run a bounded autonomous replan for the exact blocked successor: " +
      "promote one safe in-scope evidence-backed successor when available; " +
      "otherwise record a new evidence-backed blocker or coverage-backed terminal"
    );
  }
  if (summary.dead_monitor !== null) {
    return (
      "resolve a dead monitor loop with a new evidence-backed blocker, todo " +
      "supersede, runnable successor, or coverage-backed terminal before another " +
      "quiet monitor poll"
    );
  }
  if (summary.review !== null) {
    const runCount = safeNonNegativeRunCount(summary.review.run_count);
    return (
      "run a bounded autonomous replan: the last " +
      `${runCount} observed changes were judged ` +
      "not to serve an acceptance criterion or add evidence about one; name the " +
      "criterion the next slice serves and how it will be validated, or keep the " +
      "plan with a typed observation that carries new evidence"
    );
  }
  if (summary.has_periodic_review) {
    return (
      "run a bounded autonomous periodic review: keep, split, add, retire, or ask for " +
      "a decision; then update todos and select the next validated slice"
    );
  }
  return (
    "run an autonomous replan after two consecutive stalled turns before another " +
    "monitor-only or repeated action consumes the eligible turn"
  );
}

export function extraFieldsForSummary(summary: TriggerEvidenceSummary): JsonObject {
  const extraFields: JsonObject = {};
  if (summary.blocked_successor !== null && summary.blocked_successor.frontier_identity) {
    extraFields.frontier_identity = summary.blocked_successor.frontier_identity;
  } else if (summary.dead_monitor !== null && summary.dead_monitor.monitor_target_id) {
    extraFields.frontier_identity = summary.dead_monitor.monitor_target_id;
  }
  if (summary.typed_progress !== null) {
    extraFields.progress_baseline = summary.typed_progress.progress_baseline;
    extraFields.frontier_identity =
      `progress:${String(summary.typed_progress.progress_fingerprint ?? "")}`;
  }
  if (summary.review !== null) {
    if (summary.review.frontier_identity) {
      extraFields.frontier_identity = summary.review.frontier_identity;
    }
    if (isJsonObject(summary.review.progress_baseline)) {
      extraFields.progress_baseline = summary.review.progress_baseline;
    }
    if (Array.isArray(summary.review.progress_window)) {
      extraFields.progress_window = [...summary.review.progress_window];
    }
    const rawIds = summary.review.evidence_ids;
    extraFields.external_progress_review = {
      schema_version: summary.review.schema_version ?? null,
      signal: summary.review.signal ?? null,
      run_count: summary.review.run_count ?? null,
      threshold: summary.review.threshold ?? null,
      evidence_ids: Array.isArray(rawIds) ? [...rawIds] : [],
      contract_revision: summary.review.contract_revision ?? null,
      consecutive_drift: summary.review.consecutive_drift ?? null,
      unevaluated_transitions: summary.review.unevaluated_transitions ?? null,
      model_authority: "none",
      effect: "required_obligation_under_goal_policy",
    };
  }
  return extraFields;
}

function withReplanNoveltyGuidance(action: string): string {
  const normalized = action.trim();
  if (normalized.includes(noveltyMarker)) {
    return normalized;
  }
  return normalized + noveltyGuidance;
}

function lifecycleObligationFromPayload(value: JsonObject): JsonObject | null {
  const obligation = isJsonObject(value.autonomous_replan_obligation)
    ? value.autonomous_replan_obligation
    : value;
  return obligation.resolution_mode === lifecycleResolutionMode ? obligation : null;
}

function normalizedLifecycleTriggers(obligation: JsonObject): JsonObject[] {
  const rawTriggers = Array.isArray(obligation.triggers) ? obligation.triggers : [];
  const triggers: JsonObject[] = [];
  for (const rawItem of rawTriggers) {
    if (!isJsonObject(rawItem)) continue;
    if (rawItem.kind !== "completed_advancement_without_successor") continue;
    if (!normalizeTodoId(rawItem.todo_id)) continue;
    const entry: JsonObject = {};
    for (const key of ["kind", "todo_id", "completion_turn_key"] as const) {
      const val = rawItem[key];
      if (val !== undefined && val !== null) {
        entry[key] = val;
      }
    }
    triggers.push(entry);
  }
  return triggers;
}

function stringList(value: unknown, label: string): string[] {
  if (value === undefined || value === null) return [];
  if (!Array.isArray(value)) {
    throw new EffectRuntimeRequestError(`${label} must be an array`);
  }
  return value.map((item, idx) => {
    if (typeof item !== "string") {
      throw new EffectRuntimeRequestError(`${label}[${idx}] must be a string`);
    }
    return item;
  });
}

function buildCliActions(request: JsonObject): string[] {
  const payload = requireJsonObject(request.payload, "payload");
  const goalId = requireNonEmptyString(request.goal_id, "goal_id");
  const settlementArgs = typeof request.settlement_args === "string" ? request.settlement_args : "";
  const scopedCliArgs = typeof request.scoped_cli_args === "string" ? request.scoped_cli_args : "";
  const quotaSpendAction = typeof request.quota_spend_action === "string" ? request.quota_spend_action : "";
  const settlementChainReady = requireBoolean(request.settlement_chain_ready, "settlement_chain_ready");
  const commandPrefix =
    typeof request.command_prefix === "string" && request.command_prefix.trim()
      ? request.command_prefix.trim()
      : "loopx";
  const runtimeRoot = optionalNonEmptyString(request.runtime_root, "runtime_root");
  const successorCloseoutGuard = optionalNonEmptyString(
    request.successor_closeout_guard,
    "successor_closeout_guard",
  );

  const lifecycleObligation = lifecycleObligationFromPayload(payload);
  if (lifecycleObligation !== null) {
    const reentryRequest: JsonObject = {
      schema_version: TODO_LIFECYCLE_REENTRY_REQUEST_SCHEMA,
      goal_id: goalId,
      triggers: normalizedLifecycleTriggers(lifecycleObligation),
      lifecycle_actor_args: stringList(request.lifecycle_actor_args, "lifecycle_actor_args"),
      quota_scoped_args: stringList(request.quota_scoped_argv, "quota_scoped_argv"),
    };
    if (runtimeRoot !== null) {
      reentryRequest.runtime_root = runtimeRoot;
    }
    if (request.quota_guard_argv !== undefined && request.quota_guard_argv !== null) {
      reentryRequest.quota_guard_argv = stringList(request.quota_guard_argv, "quota_guard_argv");
    }
    const reentry = projectTodoLifecycleSettlementReentry(reentryRequest);
    const rawActions = reentry.next_cli_actions;
    return Array.isArray(rawActions) ? rawActions.map((entry) => String(entry)) : [];
  }

  const packet = asObjectOrEmpty(payload.replan_action_packet);
  const writebackContract = asObjectOrEmpty(packet.writeback_contract);
  const successorCommand = String(writebackContract.successor_command ?? "").trim();
  if (successorCommand) {
    if (settlementChainReady && successorCloseoutGuard) {
      return [
        "execute replan_action_packet.writeback_contract.successor_command",
        successorCloseoutGuard,
        "finish only the original Turn's returned settlement actions before ending the heartbeat; " +
          "do not execute or select its successor",
      ];
    }
    return [
      "execute replan_action_packet.writeback_contract.successor_command",
      "on host_action=end_current_heartbeat: stop",
    ];
  }

  const obligation = isJsonObject(payload.autonomous_replan_obligation)
    ? payload.autonomous_replan_obligation
    : payload;
  const preferredInput = writebackContract.preferred_input;
  if (preferredInput === "verified_replan_writeback") {
    return settlementChainReady ? [quotaSpendAction] : [];
  }

  let semanticDeltaArgs = "";
  if (preferredInput !== "exact_historical_ack") {
    const explicitSemanticArgs = writebackContract.cli_semantic_args;
    if (explicitSemanticArgs) {
      semanticDeltaArgs = String(explicitSemanticArgs);
    } else {
      const reqResult = projectReplanSemantics({
        operation: "requirements",
        obligation,
      });
      semanticDeltaArgs = String(reqResult.cli_semantic_args ?? "");
    }
  }

  const deliveryArgs = settlementChainReady
    ? "--delivery-batch-scale single_surface --delivery-outcome outcome_progress "
    : "";
  const refreshAction =
    `${commandPrefix} --format json refresh-state --goal-id ${goalId} ` +
    "--progress-scope agent_lane " +
    "--classification bounded_replan_progress " +
    "--delivery-boundary semantic_closeout " +
    `${deliveryArgs}${semanticDeltaArgs}${settlementArgs}${scopedCliArgs}`;
  return settlementChainReady ? [refreshAction, quotaSpendAction] : [refreshAction];
}

function legacyRevisionKey(kind: string, frontierRevision: unknown): string {
  return pythonCanonicalJsonDumps([kind, frontierRevision ?? null]);
}

function extractTriggerIdentities(
  rawTriggers: unknown,
): { triggerIdentity: JsonObject[]; legacyRevisions: Map<string, string> } {
  const triggerIdentity: JsonObject[] = [];
  const legacyRevisions = new Map<string, string>();
  if (!Array.isArray(rawTriggers)) {
    return { triggerIdentity, legacyRevisions };
  }
  for (const trigger of rawTriggers) {
    if (!isJsonObject(trigger)) continue;
    const kind = trigger.kind;
    let keys: readonly string[] = baseIdentityKeys;
    if (kind === "completed_advancement_without_successor") {
      keys = [...keys, "todo_id", "completion_turn_key"];
    } else if (typeof kind === "string" && periodicReviewKinds.has(kind)) {
      keys = [...keys, "latest_generated_at", "oldest_counted_generated_at"];
    }
    const entry: JsonObject =
      kind !== undefined && kind !== null ? { kind: kind as JsonValue } : {};
    for (const key of keys) {
      const val = trigger[key];
      if (val !== undefined && val !== null) {
        if (key === "frontier_revision" && Object.hasOwn(trigger, "obligation_identity_revision")) {
          entry[key] = trigger.obligation_identity_revision ?? null;
        } else {
          entry[key] = val;
        }
      }
    }
    triggerIdentity.push(entry);
    const legacyRev = trigger.legacy_frontier_revision;
    if (
      typeof kind === "string" &&
      legacyRevisionKinds.has(kind) &&
      typeof legacyRev === "string"
    ) {
      legacyRevisions.set(
        legacyRevisionKey(kind, trigger.frontier_revision),
        legacyRev,
      );
    }
  }
  return { triggerIdentity, legacyRevisions };
}

export function ensureReplanNoveltyPolicy(rawObligation: unknown): JsonObject {
  const normalized: JsonObject = { ...requireJsonObject(rawObligation, "obligation") };
  const isLifecycle = normalized.resolution_mode === lifecycleResolutionMode;
  const policy: JsonObject = {
    schema_version: noveltyPolicySchema,
    evidence_source: "compact_run_history",
    delivery: "host_projected",
    writeback: isLifecycle ? "todo_lifecycle_or_typed_successor" : "typed_semantic_delta",
  };
  if (isLifecycle) {
    normalized.recommended_action = String(
      normalized.recommended_action || "settle the exact completed Todo lifecycle",
    ).trim();
  } else {
    normalized.recommended_action = withReplanNoveltyGuidance(
      String(normalized.recommended_action || "run a bounded autonomous replan"),
    );
  }
  normalized.replan_novelty_policy = policy;

  const rearmedAfter = normalizeReplanObligationId(normalized.rearmed_after_obligation_id);
  if (rearmedAfter) {
    normalized.rearmed_after_obligation_id = rearmedAfter;
  } else {
    delete normalized.rearmed_after_obligation_id;
  }

  const { triggerIdentity, legacyRevisions } = extractTriggerIdentities(normalized.triggers);
  const identityPayload: JsonObject = {
    schema_version: normalized.schema_version ?? null,
    agent_id: normalized.agent_id ?? null,
    frontier_identity: normalized.frontier_identity ?? null,
    rearmed_after_obligation_id: rearmedAfter,
    trigger_identity: triggerIdentity,
  };
  normalized.obligation_id = obligationDigest(identityPayload);

  if (legacyRevisions.size > 0) {
    const legacyIdentity = triggerIdentity.map((entry) => {
      if (!Object.hasOwn(entry, "frontier_revision")) {
        return entry;
      }
      const kind = entry.kind;
      const rev = entry.frontier_revision ?? null;
      const mapped =
        typeof kind === "string"
          ? legacyRevisions.get(legacyRevisionKey(kind, rev))
          : undefined;
      return {
        ...entry,
        frontier_revision: mapped !== undefined ? mapped : rev,
      };
    });
    normalized.legacy_obligation_id = obligationDigest({
      ...identityPayload,
      trigger_identity: legacyIdentity,
    });
  } else {
    delete normalized.legacy_obligation_id;
  }
  return normalized;
}

export function evaluateAutonomousReplanPolicy(value: unknown): JsonObject {
  const request = requireJsonObject(value, "work_item.autonomous_replan_policy.evaluate params");
  const operation = requireNonEmptyString(request.operation, "operation");

  if (operation === "summarize_trigger_evidence") {
    return summarizeTriggerEvidence(request.evidence);
  }
  if (operation === "todo_actions_for_summary") {
    const summary = parseSummaryObject(request.summary);
    const firstOpenText =
      typeof request.first_open_text === "string" && request.first_open_text
        ? request.first_open_text
        : null;
    const firstOpenPriority =
      request.first_open_priority !== undefined ? request.first_open_priority : null;
    return {
      todo_actions: todoActionsForSummary(summary, firstOpenText, firstOpenPriority),
    };
  }
  if (operation === "recommended_action_for_summary") {
    const summary = parseSummaryObject(request.summary);
    return { recommended_action: recommendedActionForSummary(summary) };
  }
  if (operation === "extra_fields_for_summary") {
    const summary = parseSummaryObject(request.summary);
    return { extra_fields: extraFieldsForSummary(summary) };
  }
  if (operation === "build_cli_actions") {
    return { next_cli_actions: buildCliActions(request) };
  }
  if (operation === "ensure_novelty_policy") {
    return { obligation: ensureReplanNoveltyPolicy(request.obligation) };
  }

  throw new EffectRuntimeRequestError(
    `unsupported autonomous_replan_policy operation: ${operation}`,
  );
}
