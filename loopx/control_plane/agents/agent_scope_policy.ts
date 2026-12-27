/**
 * TypeScript single-authority policy for agent-scoped lane fallback,
 * user-todo override, lane frontier hint, and no-candidate frontier decisions.
 */

import {authorityUnicodeCompare} from "../coordination/authority_store_codec.ts";
import {
  compactPythonWhitespace,
  isPythonWhitespaceCode,
  stripPythonWhitespace,
} from "../coordination/python_whitespace.ts";
import type {JsonObject} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {requireJsonObject} from "../runtime_decode.ts";
import {projectTodoSummaryDisplay} from "../todos/context_projection.ts";
import {selectScopedGateFallback} from "../todos/decision_scope.ts";
import {removedTodoContinuationPolicy} from "../todos/legacy_continuation_policy_migration.ts";
import {legacyTodoPriority, todoPriorityRank} from "../todos/priority.ts";
import {
  id as normalizeTodoId,
  pythonFieldInteger,
  readAgent,
  readExcludedAgents,
  readResume,
  readScope,
  readScopes,
  taskClass,
} from "../todos/read_codec.ts";
import {
  materializeResumePlanningRequest,
  projectTodoResumePlanning,
} from "../todos/resume_planning.ts";
import {TODO_DECISION_SCOPE_OUTCOME_SCHEMA_VERSION} from "../todos/user_completion_types.ts";
import {
  AGENT_SCOPE_FRONTIER_ACTIONS,
  AgentScopeFrontierAction,
  type AgentScopeFrontierActionValue,
} from "./agent_scope_frontier.generated.ts";

const LANE_FRONTIER_HINT_SCHEMA = "agent_lane_frontier_hint_v0";
const SCOPE_MISSING_INDEX = 999999;

const SCOPE_USER_GATE_HINTS: readonly string[] = [
  "approval",
  "approve",
  "boundary",
  "gate",
  "blocker",
  "credential",
  "private",
  "production",
  "leaderboard",
  "submission",
  "public_claim",
];

const SCOPE_WAIT_HINT_CANDIDATES: readonly (readonly [string, string])[] = [
  ["blocked_todo_wait_candidates", "current_agent_blocker"],
  ["blocked_successor_wait_candidates", "blocked_successor_resume_pending"],
  ["blocking_handoff_gates", "blocked_by_other_agent_frontier"],
  ["other_agent_claimed_items", "blocked_by_other_agent_frontier"],
];

interface NormalizedLaneContext {
  isDueMonitorAttempt: boolean;
  requiresCurrentAgentAttempt: boolean;
  lane: string;
  hasAdvancementContract: boolean;
  selectedTodoId: string | null;
  monitorDueItems: JsonObject[];
}

interface FrontierDecision {
  agent_id: string;
  action: AgentScopeFrontierActionValue;
  quiet_noop_allowed: boolean;
  spend_policy: string;
  reason: string;
  recommended_action: string;
  candidate_counts: JsonObject;
  requires_replan: boolean;
  extra_fields: JsonObject;
}

interface NoCandidateContext {
  agentId: string;
  summary: JsonObject;
  currentAgentCount: number;
  unclaimedCount: number;
  hasAdvancementContract: boolean;
  resumePlanning: () => JsonObject;
  counts: (extra?: Record<string, number>) => JsonObject;
}

function isPlainObject(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function asDict(value: unknown): JsonObject {
  return isPlainObject(value) ? value : {};
}

function dictItems(value: unknown): JsonObject[] {
  return Array.isArray(value) ? value.filter(isPlainObject) : [];
}

function firstDict(mapping: JsonObject, key: string): JsonObject {
  const items = dictItems(mapping[key]);
  return items.length > 0 ? items[0]! : {};
}

function isPythonTruthy(value: unknown): boolean {
  if (value === null || value === undefined || value === false || value === "") {
    return false;
  }
  if (typeof value === "number") {
    return value !== 0 && !Number.isNaN(value);
  }
  if (Array.isArray(value)) {
    return value.length > 0;
  }
  if (isPlainObject(value)) {
    return Object.keys(value).length > 0;
  }
  return true;
}

function pyStr(value: unknown): string {
  if (value === null || value === undefined) {
    return "None";
  }
  if (typeof value === "string") {
    return value;
  }
  if (typeof value === "boolean") {
    return value ? "True" : "False";
  }
  if (typeof value === "number") {
    return String(value);
  }
  return JSON.stringify(value);
}

function pyTruthyStr(value: unknown): string {
  return isPythonTruthy(value) ? pyStr(value) : "";
}

function rstripPythonWhitespace(value: string): string {
  let end = value.length;
  while (end > 0 && isPythonWhitespaceCode(value.charCodeAt(end - 1))) {
    end -= 1;
  }
  return end === value.length ? value : value.slice(0, end);
}

export function compactScopeActionText(value: unknown, limit = 220): string | null {
  if (value === null || value === undefined) {
    return null;
  }
  const text = compactPythonWhitespace(pyStr(value));
  if (!text) {
    return null;
  }
  const chars = Array.from(text);
  if (chars.length <= limit) {
    return text;
  }
  const prefix = rstripPythonWhitespace(chars.slice(0, Math.max(0, limit - 3)).join(""));
  return `${prefix}...`;
}

function intValue(value: unknown): number {
  if (typeof value === "boolean") {
    return value ? 1 : 0;
  }
  if (typeof value === "number") {
    return Number.isFinite(value) ? Math.trunc(value) : 0;
  }
  if (typeof value === "string") {
    const trimmed = stripPythonWhitespace(value);
    if (!trimmed) {
      return 0;
    }
    const parsed = pythonFieldInteger({v: value}, "v", Number.NaN);
    return Number.isNaN(parsed) ? 0 : parsed;
  }
  return 0;
}

function openTodoCount(rawCount: unknown): number {
  if (rawCount === null || rawCount === undefined || rawCount === "") {
    return 0;
  }
  if (typeof rawCount === "boolean") {
    return rawCount ? 1 : 0;
  }
  if (typeof rawCount === "number") {
    return Number.isFinite(rawCount) ? Math.max(0, Math.trunc(rawCount)) : 0;
  }
  if (typeof rawCount === "string") {
    const parsed = pythonFieldInteger({v: rawCount}, "v", 0);
    return Math.max(0, parsed);
  }
  return 0;
}

function todoLabel(
  item: JsonObject,
  keys: readonly string[] = ["todo_id"],
  fallback = "",
): string {
  for (const key of keys) {
    const label = stripPythonWhitespace(pyTruthyStr(item[key]));
    if (label) {
      return label;
    }
  }
  return fallback;
}

function todoIdentity(
  item: JsonObject,
  keys: readonly string[] = ["todo_id", "index", "text"],
): string {
  for (const key of keys) {
    if (isPythonTruthy(item[key])) {
      return pyStr(item[key]);
    }
  }
  return "";
}

function firstCompactTodoId(items: unknown): string | null {
  for (const item of dictItems(items)) {
    const todoId = normalizeTodoId(item.todo_id);
    if (todoId) {
      return todoId;
    }
  }
  return null;
}

function normalizeTodoStatus(value: unknown): string | null {
  if (typeof value !== "string") {
    return null;
  }
  const normalized = stripPythonWhitespace(value).toLowerCase();
  return ["open", "done", "blocked", "deferred"].includes(normalized) ? normalized : null;
}

function normalizeGlobalGate(value: unknown): boolean {
  if (typeof value === "boolean") {
    return value;
  }
  const token = compactPythonWhitespace(pyTruthyStr(value)).toLowerCase();
  return ["1", "true", "yes", "y", "global_gate", "global-gate"].includes(token);
}

function normalizeDecisionScopeOutcomes(raw: unknown): JsonObject[] {
  const parseOutcome = (value: unknown): string | null => {
    const token = typeof value === "string" ? stripPythonWhitespace(value).toLowerCase() : "";
    return ["approve", "reject", "cancel"].includes(token) ? token : null;
  };
  const outcomes: JsonObject[] = [];
  const entries = Array.isArray(raw) ? raw : typeof raw === "string" ? raw.split(",") : [raw];
  for (const value of entries) {
    const parts = typeof value === "string" ? value.split("|", 3) : [];
    const source = asDict(value);
    const decision = parseOutcome(source.outcome ?? parts[0]);
    const scope = readScope(source.decision_scope || source.scope || parts[1]);
    const todo = normalizeTodoId(source.source_todo_id ?? parts[2]);
    if (!decision || !scope || !todo) {
      continue;
    }
    const record: JsonObject = {
      schema_version: TODO_DECISION_SCOPE_OUTCOME_SCHEMA_VERSION,
      outcome: decision,
      decision_scope: scope,
      source_todo_id: todo,
    };
    const existing = outcomes.findIndex((row) => {
      const prior = asDict(row.decision_scope);
      return (
        prior.kind === scope.kind &&
        prior.granularity === scope.granularity &&
        prior.scope_key === scope.scope_key
      );
    });
    if (existing < 0) {
      outcomes.push(record);
    } else {
      outcomes[existing] = record;
    }
  }
  return outcomes;
}

function todoItemTaskClass(item: JsonObject): string {
  const parts: string[] = [];
  for (const key of ["title", "text"] as const) {
    const raw = pyTruthyStr(item[key]);
    if (stripPythonWhitespace(raw)) {
      parts.push(raw);
    }
  }
  return taskClass({...item, text: parts.join(" ")});
}

function todoItemIsActionableOpen(item: JsonObject): boolean {
  const guard = item.goal_acceptance_guard;
  if (isPlainObject(guard) && guard.allowed === false) {
    return false;
  }
  if (item.done === true) {
    return false;
  }
  const status = normalizeTodoStatus(item.status) ?? "open";
  if (status !== "open") {
    return false;
  }
  if (readResume(item.resume_when)) {
    return item.resume_ready === true;
  }
  return true;
}

function todoItemIsDeferred(item: JsonObject): boolean {
  return (normalizeTodoStatus(item.status) ?? "") === "deferred";
}

function todoItemHasRemovedContinuationPolicy(item: JsonObject): boolean {
  return Boolean(
    removedTodoContinuationPolicy(
      stripPythonWhitespace(pyTruthyStr(item.removed_continuation_policy)),
    ),
  );
}

function todoItemExcludesAgent(item: JsonObject, agentId: string | null): boolean {
  const normalized = readAgent(agentId);
  return Boolean(normalized && readExcludedAgents(item.excluded_agents).includes(normalized));
}

function todoItemClaimedByAgentOrUnclaimed(item: JsonObject, agentId: string | null): boolean {
  if (todoItemHasRemovedContinuationPolicy(item)) {
    return false;
  }
  const normalized = readAgent(agentId);
  if (!normalized) {
    return true;
  }
  if (readExcludedAgents(item.excluded_agents).includes(normalized)) {
    return false;
  }
  const claimedBy = readAgent(item.claimed_by);
  return !claimedBy || claimedBy === normalized;
}

function todoItemMatchesAgentOrUnclaimed(item: JsonObject, agentId: string | null): boolean {
  const normalized = readAgent(agentId);
  if (!normalized) {
    return true;
  }
  if (todoItemExcludesAgent(item, normalized)) {
    return false;
  }
  return todoItemClaimedByAgentOrUnclaimed(item, normalized);
}

function todoItemPriorityRank(item: JsonObject): number {
  if (Object.hasOwn(item, "priority")) {
    return todoPriorityRank(item.priority);
  }
  const raw = pyTruthyStr(item.text) || pyTruthyStr(item.title);
  const parsed = legacyTodoPriority(raw).priority;
  return todoPriorityRank(parsed);
}

function presentationDisplayOrder(item: JsonObject): number | null {
  const schema = item.schema_version;
  if (schema === "todo_domain_record_v0") {
    return null;
  }
  const sourceSection = item.source_section;
  const hasSection =
    typeof sourceSection === "string" && stripPythonWhitespace(sourceSection).length > 0;
  if ((schema === null || schema === undefined) && !hasSection) {
    return null;
  }
  const rawIndex = item.index;
  return typeof rawIndex === "number" && Number.isInteger(rawIndex) && rawIndex >= 0
    ? rawIndex
    : null;
}

function todoPresentationSortKey(item: JsonObject): [number, number, string, string] {
  const priority = todoItemPriorityRank(item);
  const displayOrder = presentationDisplayOrder(item);
  if (displayOrder !== null) {
    return [priority, displayOrder, "", ""];
  }
  const timestamp = pyTruthyStr(item.completed_at) || pyTruthyStr(item.updated_at);
  const todoId = pyTruthyStr(item.todo_id);
  return [priority, SCOPE_MISSING_INDEX, timestamp, todoId];
}

function comparePresentationItems(left: JsonObject, right: JsonObject): number {
  const a = todoPresentationSortKey(left);
  const b = todoPresentationSortKey(right);
  return (
    a[0] - b[0] ||
    a[1] - b[1] ||
    authorityUnicodeCompare(a[2], b[2]) ||
    authorityUnicodeCompare(a[3], b[3])
  );
}

export function sortedClaimants(
  items: readonly JsonObject[],
  excludedAgent: string | null = null,
): string[] {
  const claimants = new Set<string>();
  for (const item of items) {
    if (
      excludedAgent !== null &&
      !readExcludedAgents(item.excluded_agents).includes(excludedAgent)
    ) {
      continue;
    }
    const claimedBy = readAgent(item.claimed_by);
    if (claimedBy) {
      claimants.add(claimedBy);
    }
  }
  return [...claimants].sort(authorityUnicodeCompare);
}

function compactSummaryItem(item: JsonObject, text: string): JsonObject {
  const rows = projectTodoSummaryDisplay({
    items: [{record: item, text}],
    strip_text: false,
  });
  return rows[0]!;
}

function compactSummaryItems(items: readonly JsonObject[], stripText = true): JsonObject[] {
  if (items.length === 0) {
    return [];
  }
  return projectTodoSummaryDisplay({
    items: items.map((item) => ({record: item})),
    strip_text: stripText,
  });
}

function isUserGateTodoItem(item: JsonObject): boolean {
  const explicitTaskClass = stripPythonWhitespace(pyTruthyStr(item.task_class));
  if (explicitTaskClass) {
    return todoItemTaskClass(item) === "user_gate";
  }
  if (todoItemTaskClass(item) === "user_gate") {
    return true;
  }
  const actionKind = stripPythonWhitespace(pyTruthyStr(item.action_kind)).toLowerCase();
  if (!actionKind) {
    return false;
  }
  return SCOPE_USER_GATE_HINTS.some((hint) => actionKind.includes(hint));
}

function sameUserGateKey(left: JsonObject, right: JsonObject): boolean {
  const norm = (value: unknown): unknown => (value === undefined ? null : value);
  return (
    norm(left.todo_id) === norm(right.todo_id) &&
    norm(left.index) === norm(right.index) &&
    norm(left.text) === norm(right.text)
  );
}

function openUserGateTodoItems(summary: unknown): JsonObject[] {
  if (!isPlainObject(summary)) {
    return [];
  }
  const candidates: JsonObject[] = [];
  for (const key of ["gate_open_items", "first_open_items", "items", "backlog_items"] as const) {
    const values = summary[key];
    if (!Array.isArray(values)) {
      continue;
    }
    for (const item of values) {
      if (!isPlainObject(item) || item.done === true) {
        continue;
      }
      if (!isUserGateTodoItem(item)) {
        continue;
      }
      if (candidates.some((existing) => sameUserGateKey(existing, item))) {
        continue;
      }
      candidates.push(item);
    }
  }
  return candidates;
}

function countAdvancementItems(items: unknown, claimedBy: string | null = null): number {
  if (!Array.isArray(items)) {
    return 0;
  }
  const normalizedClaimedBy =
    claimedBy === "__unclaimed__"
      ? "__unclaimed__"
      : claimedBy !== null
        ? readAgent(claimedBy)
        : null;
  let count = 0;
  for (const item of items) {
    if (
      !isPlainObject(item) ||
      !todoItemIsActionableOpen(item) ||
      todoItemTaskClass(item) !== "advancement_task"
    ) {
      continue;
    }
    const itemClaimedBy = readAgent(item.claimed_by);
    if (normalizedClaimedBy === "__unclaimed__") {
      if (itemClaimedBy) {
        continue;
      }
    } else if (normalizedClaimedBy !== null && itemClaimedBy !== normalizedClaimedBy) {
      continue;
    }
    count += 1;
  }
  return count;
}

function selectableUnclaimedAdvancementCount(agentTodoSummary: JsonObject): number {
  const executableItems = agentTodoSummary.executable_backlog_items;
  const sourceItems = Array.isArray(executableItems)
    ? executableItems
    : agentTodoSummary.unclaimed_priority_open_items;
  return countAdvancementItems(sourceItems, "__unclaimed__");
}

function todoScopedRunnableAdvancementCount(
  summary: JsonObject,
  agentId: string,
): number | null {
  const counts = summary.work_counts;
  if (
    isPlainObject(counts) &&
    counts.schema_version === "todo_work_counts_v0" &&
    counts.complete === true &&
    counts.agent_id === agentId &&
    typeof counts.advancement === "number" &&
    Number.isInteger(counts.advancement) &&
    counts.advancement >= 0
  ) {
    return counts.advancement;
  }
  return null;
}

function parseFrontierAction(value: unknown): AgentScopeFrontierActionValue | null {
  const candidate = pyTruthyStr(value);
  return (AGENT_SCOPE_FRONTIER_ACTIONS as readonly string[]).includes(candidate)
    ? (candidate as AgentScopeFrontierActionValue)
    : null;
}

function buildFrontierHint(
  agentId: string,
  decision: string,
  options: {
    reasonCode: string;
    source?: string;
    quietNoopAllowed?: boolean;
    targetTodoId?: string | null;
    nextCliAction?: string | null;
  },
): JsonObject {
  const hint: JsonObject = {
    schema_version: LANE_FRONTIER_HINT_SCHEMA,
    decision,
    agent_id: agentId,
    agent_model: "peer_v1",
    source: options.source ?? "agent_scope_frontier",
    reason_code: options.reasonCode,
    quiet_noop_allowed: options.quietNoopAllowed ?? false,
    uses_structured_frontier: true,
  };
  if (options.targetTodoId) {
    hint.target_todo_id = options.targetTodoId;
  }
  if (options.nextCliAction) {
    hint.next_cli_action = options.nextCliAction;
  }
  return hint;
}

function successorReplanFrontierHint(
  frontier: JsonObject,
  goalId: string,
  agentId: string,
): JsonObject | null {
  const clearedTodoId = firstCompactTodoId(frontier.cleared_without_successor_handoff_gates);
  if (clearedTodoId) {
    return buildFrontierHint(agentId, "record_no_followup", {
      reasonCode: "cleared_handoff_without_successor",
      targetTodoId: clearedTodoId,
      nextCliAction:
        `loopx todo complete --goal-id ${goalId} --todo-id ${clearedTodoId} ` +
        `--agent-id ${agentId} --no-follow-up --evidence '<public-safe rationale>'`,
    });
  }
  if (isPythonTruthy(frontier.dependency_cycle_candidates)) {
    return null;
  }
  const monitorCandidate = firstDict(frontier, "monitor_blocked_resume_candidates");
  if (Object.keys(monitorCandidate).length > 0) {
    const monitorBlockerId = normalizeTodoId(monitorCandidate.blocking_monitor_todo_id);
    const targetTodoId = normalizeTodoId(monitorCandidate.todo_id);
    return buildFrontierHint(agentId, "add_next_advancement", {
      reasonCode: "resume_blocked_by_open_monitor",
      targetTodoId: targetTodoId ?? monitorBlockerId,
      nextCliAction: monitorBlockerId
        ? `loopx todo complete --goal-id ${goalId} --todo-id ${monitorBlockerId} ` +
          `--agent-id ${agentId} --evidence '<validated gate evidence>'`
        : null,
    });
  }
  const routeCandidate = firstDict(frontier, "route_continuation_replan_candidates");
  if (Object.keys(routeCandidate).length > 0) {
    const routeTarget =
      normalizeTodoId(routeCandidate.todo_id) ??
      normalizeTodoId(routeCandidate.route_id) ??
      normalizeTodoId(routeCandidate.route_key);
    return buildFrontierHint(agentId, "add_next_advancement", {
      reasonCode: "route_continuation_replan_required",
      targetTodoId: routeTarget,
      nextCliAction:
        `loopx todo add --goal-id ${goalId} --role agent ` +
        "--text '<public-safe route continuation advancement todo>'",
    });
  }
  return buildFrontierHint(agentId, "add_next_advancement", {
    reasonCode: "successor_replan_required",
    targetTodoId: firstCompactTodoId(frontier.deferred_resume_candidates),
  });
}

function waitFrontierHint(frontier: JsonObject, agentId: string): JsonObject {
  for (const [key, reasonCode] of SCOPE_WAIT_HINT_CANDIDATES) {
    const targetTodoId = firstCompactTodoId(frontier[key]);
    if (targetTodoId) {
      return buildFrontierHint(agentId, "quiet_noop_blocker", {
        reasonCode,
        targetTodoId,
        quietNoopAllowed: true,
      });
    }
  }
  return buildFrontierHint(agentId, "add_next_advancement", {
    reasonCode: "no_current_agent_advancement_todo",
    quietNoopAllowed: true,
  });
}

function blockingHandoffCopy(agentId: string, owner: string): [string, string] {
  const reason =
    `current agent ${agentId} has no current/unclaimed advancement ` +
    `candidate; blocking handoff work is claimed by ${owner}`;
  const recommendedAction =
    `Keep ${agentId} active but quiet: wait for ${owner} to finish the ` +
    "blocking handoff, reassign it, or create a concrete current-agent/" +
    "unclaimed advancement todo before delivery.";
  return [reason, recommendedAction];
}

function collectLaneOrFallback(
  summary: JsonObject,
  laneKeys: readonly string[],
  fallbackKey: string,
  fallbackPredicate: (item: JsonObject) => boolean,
): JsonObject[] {
  const candidates: JsonObject[] = [];
  for (const key of laneKeys) {
    candidates.push(...dictItems(summary[key]));
  }
  if (candidates.length > 0) {
    return candidates;
  }
  return dictItems(summary[fallbackKey]).filter(fallbackPredicate);
}

function selectAndCompactCandidates(
  items: readonly JsonObject[],
  options: {
    predicate: (item: JsonObject) => boolean;
    identityKeys?: readonly string[];
    requireIdentity?: boolean;
    copyFields?: readonly string[];
    copyTruthyOnly?: boolean;
    defaults?: JsonObject;
  },
): JsonObject[] {
  const identityKeys = options.identityKeys ?? ["todo_id", "index", "text"];
  const requireIdentity = options.requireIdentity ?? false;
  const copyFields = options.copyFields ?? [];
  const copyTruthyOnly = options.copyTruthyOnly ?? false;
  const unique: JsonObject[] = [];
  const seen = new Set<string>();
  for (const item of items) {
    if (!options.predicate(item)) {
      continue;
    }
    const identity = todoIdentity(item, identityKeys);
    if ((requireIdentity && !identity) || seen.has(identity)) {
      continue;
    }
    seen.add(identity);
    unique.push(item);
  }
  const compacts = compactSummaryItems(unique, true);
  for (let i = 0; i < unique.length; i += 1) {
    const item = unique[i]!;
    const compact = compacts[i]!;
    if (options.defaults) {
      Object.assign(compact, options.defaults);
    }
    for (const field of copyFields) {
      const value = item[field];
      if (copyTruthyOnly ? isPythonTruthy(value) : value !== null && value !== undefined) {
        compact[field] = value;
      }
    }
  }
  return compacts.sort(comparePresentationItems);
}

function agentScopeDeferredResumeCandidates(
  summary: JsonObject,
  agentId: string | null,
): JsonObject[] {
  const candidates = collectLaneOrFallback(
    summary,
    ["current_agent_deferred_resume_candidates", "unclaimed_deferred_resume_candidates"],
    "deferred_resume_candidates",
    (item) => todoItemClaimedByAgentOrUnclaimed(item, agentId),
  );
  return selectAndCompactCandidates(candidates, {
    predicate: (item) =>
      !todoItemExcludesAgent(item, agentId) &&
      item.resume_ready === true &&
      todoItemIsDeferred(item),
  });
}

function agentScopeMonitorBlockedResumeCandidates(
  summary: JsonObject,
  agentId: string | null,
): JsonObject[] {
  const keys = agentId
    ? [
        "current_agent_monitor_blocked_resume_candidates",
        "unclaimed_monitor_blocked_resume_candidates",
      ]
    : ["monitor_blocked_resume_candidates"];
  const candidates: JsonObject[] = [];
  for (const key of keys) {
    candidates.push(...dictItems(summary[key]));
  }
  return selectAndCompactCandidates(candidates, {
    predicate: (item) =>
      !todoItemExcludesAgent(item, agentId) &&
      todoItemTaskClass(item) === "advancement_task" &&
      item.resume_ready === false,
    copyFields: ["blocking_monitor_todo_id"],
    copyTruthyOnly: true,
  });
}

function agentScopeHandoffGatesByState(
  summary: JsonObject,
  agentId: string | null,
  gateState: string,
  preferredKey: string,
): JsonObject[] {
  if (!agentId) {
    return [];
  }
  const rawGates = Array.isArray(summary[preferredKey])
    ? summary[preferredKey]
    : summary.handoff_gates;
  const selected: JsonObject[] = [];
  const seen = new Set<string>();
  for (const item of dictItems(rawGates)) {
    if (
      !readExcludedAgents(item.excluded_agents).includes(agentId) ||
      item.gate_state !== gateState
    ) {
      continue;
    }
    const identity = todoIdentity(item);
    if (seen.has(identity)) {
      continue;
    }
    seen.add(identity);
    selected.push({...item, text: stripPythonWhitespace(pyTruthyStr(item.text))});
  }
  return selected;
}

function agentScopeBlockingHandoffGates(
  summary: JsonObject,
  agentId: string | null,
): JsonObject[] {
  const selected = agentScopeHandoffGatesByState(
    summary,
    agentId,
    "blocking",
    "current_agent_handoff_gates",
  );
  return selected.sort(comparePresentationItems);
}

function agentScopeRouteContinuationReplanCandidates(
  summary: JsonObject,
  agentId: string | null,
): JsonObject[] {
  const candidates = collectLaneOrFallback(
    summary,
    [
      "current_agent_route_continuation_replan_candidates",
      "unclaimed_route_continuation_replan_candidates",
    ],
    "route_continuation_replan_candidates",
    (item) => todoItemMatchesAgentOrUnclaimed(item, agentId),
  );
  return selectAndCompactCandidates(candidates, {
    predicate: (item) =>
      todoItemMatchesAgentOrUnclaimed(item, agentId) &&
      item.route_continuation_replan_required !== false,
    identityKeys: ["todo_id", "route_id", "route_key", "index", "text"],
    requireIdentity: true,
    copyFields: ["route_continuation_reason", "route_id", "route_key"],
    defaults: {route_continuation_replan_required: true},
  });
}

function buildResumePlanningProjection(
  summary: JsonObject,
  options: {
    agentId: string | null;
    competingPriority?: number | null;
    includeSamePriority?: boolean;
  },
): JsonObject {
  const materialized = materializeResumePlanningRequest(summary, {
    agent_id: readAgent(options.agentId),
    item_limit: 5,
    available_capabilities: null,
  });
  // Preserve optional monitor-change scope fields carried by compact_projection.py.
  const sources = materialized.sources;
  if (isPlainObject(sources)) {
    for (const [sourceKey, encodedRows] of Object.entries(sources)) {
      const rawRows = summary[sourceKey];
      if (!Array.isArray(rawRows) || !Array.isArray(encodedRows)) {
        continue;
      }
      for (let i = 0; i < encodedRows.length && i < rawRows.length; i += 1) {
        const raw = rawRows[i];
        const encoded = encodedRows[i];
        if (!isPlainObject(raw) || !isPlainObject(encoded) || !isPlainObject(encoded.payload)) {
          continue;
        }
        for (const extraKey of [
          "material_change_scope",
          "material_change_scope_generations",
        ] as const) {
          if (raw[extraKey] !== null && raw[extraKey] !== undefined) {
            encoded.payload[extraKey] = raw[extraKey];
          }
        }
      }
    }
  }
  if (options.competingPriority !== undefined && options.competingPriority !== null) {
    materialized.competing_priority = options.competingPriority;
    if (options.includeSamePriority) {
      materialized.include_same_priority = true;
    }
  }
  return projectTodoResumePlanning(materialized);
}

function normalizeLaneContext(value: unknown): NormalizedLaneContext {
  const raw = asDict(value);
  return {
    isDueMonitorAttempt: raw.is_due_monitor_attempt === true,
    requiresCurrentAgentAttempt: raw.requires_current_agent_attempt === true,
    lane: typeof raw.lane === "string" ? raw.lane : "",
    hasAdvancementContract: raw.has_advancement_contract === true,
    selectedTodoId: normalizeTodoId(raw.selected_todo_id),
    monitorDueItems: dictItems(raw.monitor_due_items),
  };
}

function gateFallbackFacts(item: JsonObject): JsonObject {
  return {
    todo_id: normalizeTodoId(item.todo_id),
    status: pyTruthyStr(item.status) || "open",
    done: item.done === true,
    claimed_by: readAgent(item.claimed_by),
    blocks_agent: readAgent(item.blocks_agent),
    global_gate: normalizeGlobalGate(item.global_gate),
    unblocks_todo_id: normalizeTodoId(item.unblocks_todo_id),
    decision_scope: readScope(item.decision_scope),
    required_decision_scopes: readScopes(item.required_decision_scopes),
    decision_scope_outcomes: normalizeDecisionScopeOutcomes(item.decision_scope_outcomes),
    is_gate: isUserGateTodoItem(item),
    action_kind: item.action_kind ?? null,
    archive_state: item.archive_state ?? null,
    resume_ready: item.resume_ready === true,
    bound_agent: readAgent(item.bound_agent),
    excluded_agents: readExcludedAgents(item.excluded_agents),
    removed: todoItemHasRemovedContinuationPolicy(item),
    task_class: todoItemTaskClass(item),
    priority_rank: todoItemPriorityRank(item),
    persisted_index: pythonFieldInteger(item, "index", SCOPE_MISSING_INDEX),
  };
}

function gateFallbackCandidates(
  agentTodoSummary: JsonObject,
  capabilityGate: unknown,
  requestedCandidate: unknown,
): JsonObject[] {
  const capabilityCandidates = isPlainObject(capabilityGate)
    ? capabilityGate.runnable_candidates
    : null;
  let advancementCandidates: JsonObject[];
  if (Array.isArray(capabilityCandidates)) {
    advancementCandidates = dictItems(capabilityCandidates);
  } else {
    const rawBacklog = agentTodoSummary.executable_backlog_items;
    advancementCandidates = dictItems(
      Array.isArray(rawBacklog) ? rawBacklog : agentTodoSummary.first_executable_items,
    );
  }
  const executableItems: JsonObject[] = [
    ...dictItems(agentTodoSummary.monitor_due_items),
    ...advancementCandidates,
    ...dictItems(agentTodoSummary.deferred_resume_candidates),
  ];
  return isPlainObject(requestedCandidate)
    ? [requestedCandidate, ...executableItems]
    : executableItems;
}

export function evaluateScopedUserGateFallback(params: JsonObject): JsonObject | null {
  if (!isPlainObject(params.user_todo_summary) || !isPlainObject(params.agent_todo_summary)) {
    return null;
  }
  const gates = openUserGateTodoItems(params.user_todo_summary);
  if (gates.length === 0) {
    return null;
  }
  const executableItems = gateFallbackCandidates(
    params.agent_todo_summary,
    params.capability_gate,
    params.requested_candidate,
  );
  if (executableItems.length === 0) {
    return null;
  }
  const rawScopeAgentId = asDict(params.agent_todo_summary.claim_scope).agent_id;
  const scopeAgentId =
    rawScopeAgentId === null || rawScopeAgentId === undefined
      ? null
      : readAgent(pyStr(rawScopeAgentId));
  const selection = selectScopedGateFallback({
    gates: gates.map(gateFallbackFacts),
    candidates: executableItems.map(gateFallbackFacts),
    agent_id: scopeAgentId,
    allow_unrelated_gate: params.allow_unrelated_gate === true,
    monitor_debt_backoff_active: params.monitor_debt_backoff_active === true,
    requested_todo_id: normalizeTodoId(params.requested_todo_id),
  });
  if (selection === null) {
    return null;
  }
  const selectedIndex = selection.selected_index as number;
  const gateIndex = selection.gate_index as number;
  const selected = executableItems[selectedIndex]!;
  const gateToSurface = gates[gateIndex]!;
  const blockedRaw = Array.isArray(selection.blocked) ? selection.blocked : [];
  const blockedItems: JsonObject[] = [];
  for (const blocked of blockedRaw.slice(0, 3)) {
    if (!isPlainObject(blocked)) {
      continue;
    }
    const candidate = executableItems[blocked.candidate_index as number]!;
    blockedItems.push({
      ...compactSummaryItem(candidate, stripPythonWhitespace(pyTruthyStr(candidate.text))),
      todo_gate_relation: blocked.relation,
    });
  }
  const selectedItem = compactSummaryItem(
    selected,
    stripPythonWhitespace(pyTruthyStr(selected.text)),
  );
  const selectedIsDeferredReplan = selection.deferred_replan === true;
  if (selectedIsDeferredReplan) {
    selectedItem.fallback_kind = "deferred_successor_replan";
  }
  if (isPythonTruthy(selection.selected_relation)) {
    selectedItem.todo_gate_relation = selection.selected_relation;
  }
  let reason: string;
  if (selection.has_blocking_gate === true) {
    reason =
      "an open user_gate blocks a scoped agent todo, but a non-dependent " +
      "executable fallback remains available";
  } else if (selectedIsDeferredReplan) {
    reason =
      "an open user_gate blocks a different action scope, but the ready " +
      "deferred successor can be replanned independently";
  } else {
    reason =
      "an open user_gate blocks a different action scope, but the selected " +
      "executable agent todo is non-dependent and safe to advance";
  }
  return {
    schema_version: "scoped_user_gate_fallback_v0",
    kind: "scoped_user_gate_fallback",
    notify_user: true,
    requires_user_action: true,
    reason,
    blocked_user_gate: compactSummaryItem(
      gateToSurface,
      stripPythonWhitespace(pyTruthyStr(gateToSurface.text)),
    ),
    blocked_agent_items: blockedItems.slice(0, 3),
    selected_executable: selectedItem,
    recommended_action: selectedIsDeferredReplan
      ? "Notify the user about the scoped gate; then reopen, supersede, or " +
        "record a no-follow-up rationale for the selected ready deferred " +
        "successor, spending only after validated writeback."
      : "Notify the user about the scoped gate; then execute the selected " +
        "non-gated fallback and spend only after validated writeback.",
  };
}

function firstTodoTextForClass(
  agentTodoSummary: unknown,
  keys: readonly string[],
  expectedClass: string,
): string | null {
  if (!isPlainObject(agentTodoSummary)) {
    return null;
  }
  for (const key of keys) {
    for (const item of dictItems(agentTodoSummary[key])) {
      if (todoItemIsActionableOpen(item) && todoItemTaskClass(item) === expectedClass) {
        const text = compactScopeActionText(item.text, 320);
        if (text) {
          return text;
        }
      }
    }
  }
  return null;
}

export function evaluateAgentScopedUserTodoOverride(params: JsonObject): JsonObject | null {
  if (
    params.state !== "operator_gate" ||
    !isPlainObject(params.agent_identity) ||
    !isPlainObject(params.user_todo_summary)
  ) {
    return null;
  }
  if (openUserGateTodoItems(params.user_todo_summary).length > 0) {
    return null;
  }
  const item = asDict(params.item);
  if (isPythonTruthy(item.operator_question) || isPythonTruthy(item.missing_gates)) {
    return null;
  }
  const selectedAction =
    firstTodoTextForClass(params.agent_todo_summary, ["first_executable_items"], "advancement_task") ??
    firstTodoTextForClass(
      params.agent_todo_summary,
      ["monitor_due_items", "monitor_open_items"],
      "continuous_monitor",
    );
  const agentId = readAgent(params.agent_identity.agent_id);
  const otherGateCount = openTodoCount(params.user_todo_summary.other_agent_scoped_open_count);
  if (otherGateCount > 0) {
    if (!selectedAction) {
      return null;
    }
    return {
      schema_version: "agent_scoped_user_gate_override_v0",
      kind: "agent_scoped_user_gate_override",
      agent_id: agentId,
      from_state: "operator_gate",
      to_state: "eligible",
      other_agent_scoped_open_count: otherGateCount,
      selected_action: selectedAction,
      reason:
        "the open user gate is scoped to another agent via blocks_agent or " +
        "claimed_by; this agent still has an executable in-scope todo",
      item_patch: {
        status: "active_state_agent_todo",
        waiting_on: "codex",
        recommended_action: selectedAction,
      },
    };
  }
  const otherActionCount = openTodoCount(
    params.user_todo_summary.other_agent_bound_user_action_open_count,
  );
  if (otherActionCount <= 0) {
    return null;
  }
  const result: JsonObject = {
    schema_version: "agent_scoped_user_action_override_v0",
    kind: "agent_scoped_user_action_override",
    agent_id: agentId,
    from_state: "operator_gate",
    to_state: selectedAction ? "eligible" : "waiting",
    other_agent_bound_user_action_open_count: otherActionCount,
    reason:
      "the only open user actions are bound to another agent; they remain " +
      "diagnostic-only for this lane and cannot create an operator gate",
    quota_patch: {
      safe_bypass_allowed: false,
      safe_bypass_kind: null,
      blocked_action_scope: null,
    },
    item_patch: {
      status: selectedAction ? "active_state_agent_todo" : "agent_scope_wait",
      waiting_on: selectedAction ? "codex" : "agent_scope",
      recommended_action: selectedAction ?? "wait for work or a user action bound to this agent",
    },
  };
  if (selectedAction) {
    result.selected_action = selectedAction;
  }
  return result;
}

export function evaluateAgentLaneFrontierHint(params: JsonObject): JsonObject | null {
  if (!isPlainObject(params.agent_identity)) {
    return null;
  }
  const agentId = readAgent(params.agent_identity.agent_id);
  if (!agentId) {
    return null;
  }
  const goalId = typeof params.goal_id === "string" ? params.goal_id : pyStr(params.goal_id);
  const laneContext = normalizeLaneContext(params.lane_context);

  if (isPlainObject(params.agent_lane_next_action)) {
    const selectedBy = pyTruthyStr(params.agent_lane_next_action.selected_by);
    const claimRequired = params.agent_lane_next_action.claim_required_before_work === true;
    const targetTodoId = normalizeTodoId(params.agent_lane_next_action.todo_id);
    if (selectedBy === "unclaimed_todo" || claimRequired) {
      return buildFrontierHint(agentId, "claim_unowned_in_scope", {
        source: "agent_lane_next_action",
        reasonCode: "unclaimed_advancement_selected",
        targetTodoId,
        nextCliAction: targetTodoId
          ? `loopx todo claim --goal-id ${goalId} --todo-id ${targetTodoId} ` +
            `--claimed-by ${agentId} --agent-id ${agentId}`
          : null,
      });
    }
  }

  if (laneContext.isDueMonitorAttempt || laneContext.requiresCurrentAgentAttempt) {
    return null;
  }

  const frontier = asDict(params.agent_scope_frontier);
  const frontierAction = parseFrontierAction(frontier.action);
  if (frontierAction === AgentScopeFrontierAction.SUCCESSOR_REPLAN_REQUIRED) {
    return successorReplanFrontierHint(frontier, goalId, agentId);
  }
  if (
    frontierAction === AgentScopeFrontierAction.AGENT_SCOPE_WAIT ||
    frontierAction === AgentScopeFrontierAction.REASSIGNMENT_REQUIRED
  ) {
    return waitFrontierHint(frontier, agentId);
  }
  if (frontierAction === AgentScopeFrontierAction.AGENT_SCOPE_EXHAUSTED) {
    return buildFrontierHint(agentId, "add_next_advancement", {
      reasonCode: "agent_scope_exhausted",
      quietNoopAllowed: true,
    });
  }

  if (!isPlainObject(params.agent_todo_summary)) {
    return null;
  }
  const currentAdvancementCount = intValue(
    params.agent_todo_summary.current_agent_claimed_advancement_count,
  );
  const currentMonitorCount = intValue(
    params.agent_todo_summary.current_agent_claimed_monitor_count,
  );
  const unclaimedCount = selectableUnclaimedAdvancementCount(params.agent_todo_summary);
  if (currentAdvancementCount === 0 && unclaimedCount === 0 && currentMonitorCount > 0) {
    return buildFrontierHint(agentId, "quiet_noop_blocker", {
      source: "agent_todo_summary",
      reasonCode: "only_current_agent_monitor_work_remains",
      quietNoopAllowed: laneContext.lane !== "advancement_task",
    });
  }
  return null;
}

function selectedCandidatePriorityFrontier(
  agentId: string,
  summary: JsonObject,
  selected: JsonObject,
  includeSamePriority = false,
): FrontierDecision | null {
  const candidates = agentScopeDeferredResumeCandidates(summary, agentId);
  if (candidates.length === 0) {
    return null;
  }
  const planning = buildResumePlanningProjection(
    {deferred_resume_candidates: candidates},
    {
      agentId,
      competingPriority: todoPresentationSortKey(selected)[0],
      includeSamePriority,
    },
  );
  const preempting = dictItems(planning.preempting_deferred_candidates);
  if (preempting.length === 0) {
    return null;
  }
  const candidateTodoId = todoLabel(preempting[0]!, ["todo_id"], "<todo_id>");
  const selectedTodoId = todoLabel(selected, ["todo_id"], "<open_todo_id>");
  const selectedLane =
    todoItemTaskClass(selected) === "continuous_monitor"
      ? "selected due monitor"
      : "selected open advancement";
  return {
    agent_id: agentId,
    action: AgentScopeFrontierAction.SUCCESSOR_REPLAN_REQUIRED,
    quiet_noop_allowed: false,
    spend_policy: "spend once after validated priority successor replan/todo writeback",
    reason:
      `ready deferred successor ${candidateTodoId} qualifies ahead of ` +
      `${selectedLane} ${selectedTodoId} under ` +
      `${includeSamePriority ? "priority and monitor debt" : "priority"}; ` +
      "resolve its lifecycle before the other work",
    recommended_action:
      "Run a bounded successor replan: reopen, supersede, " +
      `or record a no-follow-up rationale for ${candidateTodoId}.`,
    requires_replan: true,
    candidate_counts: {
      deferred_resume_candidate_count: candidates.length,
      preempted_open_candidate_count: 1,
    },
    extra_fields: {
      deferred_resume_candidates: preempting.slice(0, 3),
      preempted_open_candidate: compactSummaryItem(
        selected,
        stripPythonWhitespace(pyTruthyStr(selected.text)),
      ),
      priority_preemption: true,
    },
  };
}

function agentScopeAdvancementCounts(summary: JsonObject, agentId: string): [number, number] {
  let current = Math.max(
    intValue(summary.current_agent_claimed_advancement_count),
    countAdvancementItems(summary.current_agent_claimed_advancement_items, agentId),
  );
  let unclaimed = selectableUnclaimedAdvancementCount(summary);
  const executableItems = summary.executable_backlog_items;
  if (Array.isArray(executableItems)) {
    current = Math.max(current, countAdvancementItems(executableItems, agentId));
    unclaimed = countAdvancementItems(executableItems, "__unclaimed__");
  }
  return [current, unclaimed];
}

function dependencyCycleFrontier(context: NoCandidateContext): FrontierDecision | null {
  const repair = context.resumePlanning().dependency_cycle_replan;
  if (!isPlainObject(repair)) {
    return null;
  }
  return {
    agent_id: context.agentId,
    action: AgentScopeFrontierAction.SUCCESSOR_REPLAN_REQUIRED,
    quiet_noop_allowed: false,
    requires_replan: true,
    spend_policy: String(repair.spend_policy ?? ""),
    reason: String(repair.reason ?? ""),
    recommended_action: String(repair.recommended_action ?? ""),
    candidate_counts: context.counts({dependency_cycle_count: intValue(repair.count)}),
    extra_fields: {dependency_cycle_candidates: repair.candidates},
  };
}

function monitorBlockedResumeFrontier(context: NoCandidateContext): FrontierDecision | null {
  const candidates = agentScopeMonitorBlockedResumeCandidates(context.summary, context.agentId);
  if (candidates.length === 0) {
    return null;
  }
  const candidateId = todoLabel(candidates[0]!, ["todo_id"], "<todo_id>");
  const monitorId = todoLabel(candidates[0]!, ["blocking_monitor_todo_id"], "<monitor_todo_id>");
  return {
    agent_id: context.agentId,
    action: AgentScopeFrontierAction.SUCCESSOR_REPLAN_REQUIRED,
    quiet_noop_allowed: false,
    spend_policy: "spend once after validated standing-monitor gate repair/todo writeback",
    reason:
      `current agent ${context.agentId} has advancement todo ${candidateId} gated ` +
      `by open continuous_monitor ${monitorId}; a standing monitor cannot be the ` +
      "todo_done prerequisite for autonomous continuation",
    recommended_action:
      "Run a bounded gate-model repair before quiet wait: close/supersede " +
      `${monitorId} after validated evidence, or rewrite ${candidateId} to use ` +
      "a non-blocking monitor contract before delivery.",
    requires_replan: true,
    candidate_counts: context.counts({monitor_blocked_resume_candidate_count: candidates.length}),
    extra_fields: {monitor_blocked_resume_candidates: candidates.slice(0, 3)},
  };
}

function deferredResumeFrontier(context: NoCandidateContext): FrontierDecision | null {
  const candidates = agentScopeDeferredResumeCandidates(context.summary, context.agentId);
  if (candidates.length === 0) {
    return null;
  }
  const candidateId = todoLabel(candidates[0]!, ["todo_id"], "<todo_id>");
  return {
    agent_id: context.agentId,
    action: AgentScopeFrontierAction.SUCCESSOR_REPLAN_REQUIRED,
    quiet_noop_allowed: false,
    spend_policy: "spend once after validated successor replan/todo writeback",
    reason:
      `current agent ${context.agentId} has no open current/unclaimed advancement ` +
      "candidate, but a deferred successor resume condition is satisfied",
    recommended_action:
      "Run a bounded successor replan before delivery: reopen, supersede, or " +
      `record a no-follow-up rationale for ${candidateId}.`,
    requires_replan: true,
    candidate_counts: context.counts({deferred_resume_candidate_count: candidates.length}),
    extra_fields: {deferred_resume_candidates: candidates.slice(0, 3)},
  };
}

function blockedSuccessorWaitFrontier(context: NoCandidateContext): FrontierDecision | null {
  const planning = context.resumePlanning();
  const candidates = dictItems(planning.blocked_successor_items);
  if (candidates.length === 0) {
    return null;
  }
  const candidateId = todoLabel(candidates[0]!, ["todo_id"], "<todo_id>");
  const resumeWhen = stripPythonWhitespace(pyTruthyStr(candidates[0]!.resume_when));
  const extraFields: JsonObject = {blocked_successor_wait_candidates: candidates.slice(0, 3)};
  if (Object.hasOwn(planning, "automatic_resume_todo")) {
    extraFields.automatic_resume_todo = planning.automatic_resume_todo;
  }
  return {
    agent_id: context.agentId,
    action: AgentScopeFrontierAction.AGENT_SCOPE_WAIT,
    quiet_noop_allowed: true,
    spend_policy: "no quota spend while an exact successor resume condition is pending",
    reason:
      `current agent ${context.agentId} has exact blocked successor ${candidateId} ` +
      `waiting on ${resumeWhen}; another successor replan would duplicate the existing route`,
    recommended_action:
      `Keep ${context.agentId} active but quiet until ${resumeWhen} becomes ready; ` +
      "then resume ordinary todo/deferred-successor routing automatically.",
    requires_replan: false,
    candidate_counts: context.counts({blocked_successor_wait_count: candidates.length}),
    extra_fields: extraFields,
  };
}

function routeContinuationFrontier(context: NoCandidateContext): FrontierDecision | null {
  const candidates = agentScopeRouteContinuationReplanCandidates(context.summary, context.agentId);
  if (candidates.length === 0) {
    return null;
  }
  const routeLabel = todoLabel(candidates[0]!, ["route_id", "route_key", "todo_id"], "<route>");
  return {
    agent_id: context.agentId,
    action: AgentScopeFrontierAction.SUCCESSOR_REPLAN_REQUIRED,
    quiet_noop_allowed: false,
    spend_policy: "spend once after validated route continuation replan/todo writeback",
    reason:
      `current agent ${context.agentId} has no open current/unclaimed advancement ` +
      `candidate, but the route continuation projection requires a successor replan for ${routeLabel}`,
    recommended_action:
      "Run a bounded route continuation replan before quiet wait: create or claim " +
      `the next concrete ${context.agentId}/unclaimed advancement todo for ` +
      `${routeLabel}, or record an explicit no-follow-up rationale.`,
    requires_replan: true,
    candidate_counts: context.counts({route_continuation_replan_candidate_count: candidates.length}),
    extra_fields: {route_continuation_replan_candidates: candidates.slice(0, 3)},
  };
}

function blockingHandoffFrontier(context: NoCandidateContext): FrontierDecision | null {
  const gates = agentScopeBlockingHandoffGates(context.summary, context.agentId);
  if (gates.length === 0) {
    return null;
  }
  const claimants = sortedClaimants(gates);
  const [reason, recommendedAction] = blockingHandoffCopy(
    context.agentId,
    claimants.join(", ") || "the owning agent",
  );
  return {
    agent_id: context.agentId,
    action: AgentScopeFrontierAction.AGENT_SCOPE_WAIT,
    quiet_noop_allowed: true,
    spend_policy: "no quota spend while the current agent has no in-scope runnable candidate",
    reason,
    recommended_action: recommendedAction,
    requires_replan: false,
    candidate_counts: context.counts({blocking_handoff_gate_count: gates.length}),
    extra_fields: {
      other_claimants: claimants,
      blocking_handoff_claimants: claimants,
      blocking_handoff_gates: gates.slice(0, 3),
    },
  };
}

function clearedHandoffFrontier(context: NoCandidateContext): FrontierDecision | null {
  const gates = agentScopeHandoffGatesByState(
    context.summary,
    context.agentId,
    "cleared_without_successor",
    "current_agent_cleared_without_successor_handoff_gates",
  ).sort((left, right) => {
    const leftIdx = -intValue(left.index);
    const rightIdx = -intValue(right.index);
    if (leftIdx !== rightIdx) {
      return leftIdx - rightIdx;
    }
    return authorityUnicodeCompare(pyTruthyStr(left.todo_id), pyTruthyStr(right.todo_id));
  });
  if (gates.length === 0) {
    return null;
  }
  const blockerId = todoLabel(gates[0]!, ["todo_id"], "<todo_id>");
  const unblocksId = normalizeTodoId(gates[0]!.unblocks_todo_id);
  const targetText = unblocksId ? ` for unblocked todo ${unblocksId}` : "";
  return {
    agent_id: context.agentId,
    action: AgentScopeFrontierAction.SUCCESSOR_REPLAN_REQUIRED,
    quiet_noop_allowed: false,
    spend_policy: "spend once after validated successor replan/todo writeback",
    reason:
      `current agent ${context.agentId} has no open current/unclaimed advancement ` +
      `candidate, but blocking handoff ${blockerId}${targetText} is already done ` +
      "without a projected successor",
    recommended_action:
      "Run a bounded successor replan before quiet wait: reopen or supersede " +
      `${blockerId} into a concrete ${context.agentId}/unclaimed advancement ` +
      "todo, or record an explicit no-follow-up rationale.",
    requires_replan: true,
    candidate_counts: context.counts({cleared_without_successor_handoff_count: gates.length}),
    extra_fields: {cleared_without_successor_handoff_gates: gates.slice(0, 3)},
  };
}

function otherAgentOrExhaustedFrontier(context: NoCandidateContext): FrontierDecision | null {
  const otherItems = dictItems(context.summary.claimed_advancement_open_items).filter((item) => {
    if (!todoItemIsActionableOpen(item) || todoItemTaskClass(item) !== "advancement_task") {
      return false;
    }
    const claimedBy = readAgent(item.claimed_by);
    return claimedBy !== null && claimedBy !== "" && claimedBy !== context.agentId;
  });
  if (!context.hasAdvancementContract && otherItems.length === 0) {
    return null;
  }
  const otherClaimants = sortedClaimants(otherItems);
  const blockingClaimants = sortedClaimants(otherItems, context.agentId);
  let action: AgentScopeFrontierActionValue;
  let reason: string;
  let recommendedAction: string;
  if (blockingClaimants.length > 0) {
    action = AgentScopeFrontierAction.AGENT_SCOPE_WAIT;
    [reason, recommendedAction] = blockingHandoffCopy(
      context.agentId,
      blockingClaimants.join(", "),
    );
  } else if (otherItems.length > 0) {
    action = AgentScopeFrontierAction.REASSIGNMENT_REQUIRED;
    const owner = otherClaimants.join(", ") || "the owning agent";
    reason =
      `current agent ${context.agentId} has no current/unclaimed advancement ` +
      `candidate; visible advancement work is claimed by ${owner}`;
    recommendedAction =
      `Keep ${context.agentId} active but quiet: wait for ${owner} to finish, ` +
      "reassign, or create a concrete current-agent/unclaimed advancement todo before delivery.";
  } else {
    action = AgentScopeFrontierAction.AGENT_SCOPE_EXHAUSTED;
    reason =
      `current agent ${context.agentId} has no projected current/unclaimed ` +
      "advancement candidate despite a goal-level advancement lane";
    recommendedAction =
      `Keep ${context.agentId} active but quiet until LoopX projects a concrete ` +
      "current-agent or unclaimed advancement todo, or another peer transfers work.";
  }
  // An acknowledged outcome gap can leave the receiver quiet. The claim
  // still blocks delivery, but its former holder cannot be the resume signal.
  const declaration = asDict(asDict(context.summary.goal_acceptance_contract).outcome_requirements);
  if (otherItems.length && declaration.current_lifetime === true) {
    const claims = new Map(otherItems.map(item => [item.todo_id, readAgent(item.claimed_by)]));
    const stranded = dictItems(declaration.outcomes).some(outcome => outcome.owner_agent_id === context.agentId
      && dictItems(outcome.handoff_claims).some(claim => claim.owner_registration_missing === true
        && typeof claim.claimed_by === "string" && claims.get(claim.todo_id) === claim.claimed_by));
    if (stranded) recommendedAction =
      "A linked Todo is still claimed by an unregistered Agent. Stay quiet until authorized reassignment, " +
      "restored registration or other in-scope work. An outcome handoff does not transfer a Todo claim.";
  }
  const claimScope = asDict(context.summary.claim_scope);
  return {
    agent_id: context.agentId,
    action,
    quiet_noop_allowed: true,
    spend_policy: "no quota spend while the current agent has no in-scope runnable candidate",
    reason,
    recommended_action: recommendedAction,
    requires_replan: false,
    candidate_counts: context.counts({
      other_agent_claimed_advancement_count: otherItems.length,
      other_agent_claimed_open_count: intValue(claimScope.other_agent_claimed_open_count),
    }),
    extra_fields: {
      other_claimants: otherClaimants,
      blocking_handoff_claimants: blockingClaimants,
      other_agent_claimed_items: compactSummaryItems(otherItems.slice(0, 3), true),
    },
  };
}

function blockedTodoWaitFrontier(context: NoCandidateContext): FrontierDecision | null {
  const blockedItems = dictItems(context.resumePlanning().blocked_wait_items);
  if (blockedItems.length === 0) {
    return null;
  }
  const candidate = blockedItems[0]!;
  const condition = asDict(candidate.resume_condition);
  let recommendation =
    "Wait for the blocker to be resolved or its resume condition to become ready; " +
    "recheck when the Todo state or available work changes.";
  if (condition.kind === "pr_merged" && isPythonTruthy(condition.target)) {
    recommendation =
      `${pyStr(candidate.todo_id)} awaits merge evidence for ${pyStr(condition.target)}. ` +
      "Resume that Todo on matching evidence. Continue any independent work as it becomes available.";
  }
  return {
    agent_id: context.agentId,
    action: AgentScopeFrontierAction.AGENT_SCOPE_WAIT,
    quiet_noop_allowed: true,
    spend_policy: "no quota spend while scoped work is blocked",
    reason: `current agent ${context.agentId} has blocked work and no runnable candidate`,
    recommended_action: recommendation,
    requires_replan: false,
    candidate_counts: context.counts({blocked_todo_wait_count: blockedItems.length}),
    extra_fields: {blocked_todo_wait_candidates: blockedItems.slice(0, 3)},
  };
}

const NO_CANDIDATE_RULES: readonly ((context: NoCandidateContext) => FrontierDecision | null)[] = [
  dependencyCycleFrontier,
  monitorBlockedResumeFrontier,
  deferredResumeFrontier,
  blockedSuccessorWaitFrontier,
  routeContinuationFrontier,
  blockingHandoffFrontier,
  clearedHandoffFrontier,
  otherAgentOrExhaustedFrontier,
  blockedTodoWaitFrontier,
];

export function evaluateAgentScopeNoCandidateFrontier(
  params: JsonObject,
): FrontierDecision | null {
  if (params.candidate_should_run !== true || !isPlainObject(params.agent_identity)) {
    return null;
  }
  const agentId = readAgent(params.agent_identity.agent_id);
  if (!agentId || !isPlainObject(params.agent_todo_summary)) {
    return null;
  }
  const summary = params.agent_todo_summary;
  const laneContext = normalizeLaneContext(params.lane_context);

  if (laneContext.isDueMonitorAttempt) {
    if (params.due_monitor_can_be_preempted !== true) {
      return null;
    }
    const monitorId = laneContext.selectedTodoId;
    const monitor = laneContext.monitorDueItems.find(
      (item) => monitorId !== null && normalizeTodoId(item.todo_id) === monitorId,
    );
    return monitor !== undefined
      ? selectedCandidatePriorityFrontier(
          agentId,
          summary,
          monitor,
          params.monitor_debt_active === true,
        )
      : null;
  }

  if (isPlainObject(params.agent_lane_next_action)) {
    if (params.agent_lane_next_action.selected_by === "agent_action_selection") {
      return null;
    }
    return selectedCandidatePriorityFrontier(agentId, summary, params.agent_lane_next_action, false);
  }

  if (laneContext.requiresCurrentAgentAttempt) {
    return null;
  }

  let [currentCount, unclaimedCount] = agentScopeAdvancementCounts(summary, agentId);
  if (
    params.has_vision_wait_state === true &&
    todoScopedRunnableAdvancementCount(summary, agentId) === 0
  ) {
    currentCount = 0;
    unclaimedCount = 0;
  }
  if (currentCount > 0 || unclaimedCount > 0) {
    return null;
  }

  let cachedResumePlanning: JsonObject | undefined;
  const context: NoCandidateContext = {
    agentId,
    summary,
    currentAgentCount: currentCount,
    unclaimedCount,
    hasAdvancementContract: laneContext.hasAdvancementContract,
    resumePlanning: () => {
      cachedResumePlanning ??= buildResumePlanningProjection(summary, {agentId});
      return cachedResumePlanning;
    },
    counts: (extra = {}) => ({
      current_agent_claimed_advancement_count: currentCount,
      unclaimed_advancement_count: unclaimedCount,
      ...extra,
    }),
  };

  for (const rule of NO_CANDIDATE_RULES) {
    const decision = rule(context);
    if (decision !== null) {
      return decision;
    }
  }
  return null;
}

function evaluateDeferredResumeCandidates(params: JsonObject): JsonObject[] {
  if (!isPlainObject(params.agent_todo_summary)) {
    return [];
  }
  const agentId = typeof params.agent_id === "string" ? params.agent_id : null;
  return agentScopeDeferredResumeCandidates(params.agent_todo_summary, agentId);
}

function evaluateMonitorBlockedResumeCandidates(params: JsonObject): JsonObject[] {
  if (!isPlainObject(params.agent_todo_summary)) {
    return [];
  }
  const agentId = typeof params.agent_id === "string" ? params.agent_id : null;
  return agentScopeMonitorBlockedResumeCandidates(params.agent_todo_summary, agentId);
}

function evaluateBlockingHandoffGates(params: JsonObject): JsonObject[] {
  if (!isPlainObject(params.agent_todo_summary)) {
    return [];
  }
  const agentId = typeof params.agent_id === "string" ? params.agent_id : null;
  return agentScopeBlockingHandoffGates(params.agent_todo_summary, agentId);
}

function evaluateRouteContinuationReplanCandidates(params: JsonObject): JsonObject[] {
  if (!isPlainObject(params.agent_todo_summary)) {
    return [];
  }
  const agentId = typeof params.agent_id === "string" ? params.agent_id : null;
  return agentScopeRouteContinuationReplanCandidates(params.agent_todo_summary, agentId);
}

export function evaluateAgentScopePolicy(value: unknown): JsonObject {
  const request = requireJsonObject(value, "agent scope policy request");
  const action = typeof request.action === "string" ? request.action : "";
  switch (action) {
    case "scoped_user_gate_fallback":
      return {result: evaluateScopedUserGateFallback(request)};
    case "agent_scoped_user_todo_override":
      return {result: evaluateAgentScopedUserTodoOverride(request)};
    case "agent_lane_frontier_hint":
      return {result: evaluateAgentLaneFrontierHint(request)};
    case "agent_scope_no_candidate_frontier":
      return {result: evaluateAgentScopeNoCandidateFrontier(request)};
    case "deferred_resume_candidates":
      return {result: evaluateDeferredResumeCandidates(request)};
    case "monitor_blocked_resume_candidates":
      return {result: evaluateMonitorBlockedResumeCandidates(request)};
    case "blocking_handoff_gates":
      return {result: evaluateBlockingHandoffGates(request)};
    case "route_continuation_replan_candidates":
      return {result: evaluateRouteContinuationReplanCandidates(request)};
    default:
      throw new EffectRuntimeRequestError(`unsupported agent scope policy action: ${action}`);
  }
}
