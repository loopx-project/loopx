/**
 * TypeScript single-authority policy for goal-frontier replan rule selection
 * and autonomous replan obligation synthesis.
 *
 * Owns the 17-rule precedence interpreter, wire-order presentation indices,
 * and obligation payload builders (composing `ensureReplanNoveltyPolicy`
 * in-process so deriving a frontier obligation executes in a single crossing).
 */

import { classifyLongChainAck } from "../../todos/frontier_revision.ts";
import { projectReplanSemantics } from "../../work_items/replan_semantics.ts";
import { projectOutcomeContinuity } from "./outcome_continuity.ts";
import { canonicalAuthorityJson } from "../../coordination/authority_store_codec.ts";
import type { JsonObject, JsonValue } from "../../effect_program.ts";
import { EffectRuntimeRequestError } from "../../effect_runtime_errors.ts";
import {
  requireBoolean,
  requireInteger,
  requireJsonObject,
  requireNonEmptyString,
} from "../../runtime_decode.ts";
import {
  ensureReplanNoveltyPolicy,
  normalizeReplanObligationId,
} from "../../work_items/autonomous_replan_policy_rules.ts";

import { buildGoalFrontierProjection } from "./frontier_read_model.ts";

export const GOAL_FRONTIER_REPLAN_RULE_POLICY_REQUEST_SCHEMA =
  "goal_frontier_replan_rule_policy_request_v0";
export const GOAL_FRONTIER_REPLAN_RULE_POLICY_RESULT_SCHEMA =
  "goal_frontier_replan_rule_policy_result_v0";

export const GOAL_FRONTIER_REPLAN_RULE_DECISION_SCHEMA_VERSION =
  "goal_frontier_replan_rule_decision_v0";
export const AUTONOMOUS_REPLAN_OBLIGATION_SCHEMA_VERSION =
  "autonomous_replan_obligation_v0";
export const FRONTIER_EXHAUSTED_MONITOR_TRIGGER =
  "frontier_exhausted_monitor_lane";
export const TODO_SUCCESSION_GAP_TRIGGER =
  "completed_advancement_without_successor";

const VISION_ACCEPTANCE_GAP_TRIGGER = "vision_acceptance_gap";
const LONG_TODO_CHAIN_TRIGGER = "long_todo_chain";
const TODO_LIFECYCLE_SETTLEMENT_RESOLUTION_MODE = "todo_lifecycle_settlement";
const MONITOR_NO_CHANGE_STREAK_THRESHOLD = 5;

const GOAL_ACCEPTANCE_HOLD_TRIGGERS: ReadonlySet<string> = new Set([
  "goal_acceptance_stale",
  "goal_acceptance_unbound",
]);

const VISION_GAP_COPY_KEYS: readonly string[] = [
  "generated_at",
  "completed_todo_id",
  "completed_todo_count",
  "completed_todo_threshold",
  "completed_todo_ids",
  "vision_todo_ids",
  "frontier_revision",
  "outcome_id",
  "requirement_ids",
  "legacy_frontier_revision",
  "reason_code",
  "component_checks",
  "resolution_hint",
];

const STOP_CONDITION_SUFFIX =
  "requires private material, credentials, destructive git, production actions, or owner-only decisions";

/**
 * Stable presentation indices for the v0 wire contract. Optional rules append
 * here; their actual precedence is the explicit table in the interpreter.
 */
export const GOAL_FRONTIER_REPLAN_RULE_ORDER: readonly string[] = [
  "existing_obligation",
  "blocking_handoff_gate",
  "ready_deferred_successor",
  "open_user_todo",
  "user_action_owns_empty_frontier",
  "todo_succession_gap",
  "vision_acceptance_gap",
  "long_todo_chain",
  "current_agent_blocker",
  "monitor_no_change_streak",
  "not_monitor_only",
  "no_open_monitor",
  "advancement_remains",
  "due_monitor_execution",
  "future_monitor_wait",
  "monitor_frontier_exhausted",
  "capability_evidence_gap",
];

const RULE_INDEX_BY_NAME: ReadonlyMap<string, number> = new Map(
  GOAL_FRONTIER_REPLAN_RULE_ORDER.map((rule, index) => [rule, index]),
);

interface GoalFrontierReplanFacts {
  existing_replan_required: boolean;
  blocking_handoff_gate_count: number;
  ready_deferred_successor_count: number;
  successor_vision_required: boolean;
  idle_delegation: boolean;
  blocking_user_open_count: number;
  user_open_count: number;
  succession_gap_count: number;
  succession_gap_acknowledged: boolean;
  vision_gap_acknowledged: boolean;
  agent_advancement_count: number;
  total_frontier_advancement: number;
  acceptance_gap_count: number;
  selectable_frontier_advancement: number;
  outcome_checkpoint_replan_required: boolean;
  long_todo_chain_triggered: boolean;
  current_agent_blocker_count: number;
  capability_gap_pending: boolean;
  monitor_no_change_streak_triggered: boolean;
  monitor_only_lane: boolean;
  monitor_count: number;
  monitor_due_count: number;
  monitor_schedule_gap_count: number;
  future_monitor_schedule_present: boolean;
  monitor_lane_semantically_valid: boolean;
}

function isPlainObject(value: unknown): value is JsonObject {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function optionalBool(obj: JsonObject, key: string, defaultValue: boolean): boolean {
  const value = obj[key];
  if (value === undefined) return defaultValue;
  return requireBoolean(value, `facts.${key}`);
}

function optionalInt(obj: JsonObject, key: string, defaultValue: number): number {
  const value = obj[key];
  if (value === undefined) return defaultValue;
  return requireInteger(value, `facts.${key}`);
}

function decodeFacts(raw: unknown): GoalFrontierReplanFacts {
  const obj = requireJsonObject(raw, "facts");
  return {
    existing_replan_required: optionalBool(obj, "existing_replan_required", false),
    blocking_handoff_gate_count: optionalInt(obj, "blocking_handoff_gate_count", 0),
    ready_deferred_successor_count: optionalInt(obj, "ready_deferred_successor_count", 0),
    successor_vision_required: optionalBool(obj, "successor_vision_required", false),
    idle_delegation: optionalBool(obj, "idle_delegation", false),
    blocking_user_open_count: optionalInt(obj, "blocking_user_open_count", 0),
    user_open_count: optionalInt(obj, "user_open_count", 0),
    succession_gap_count: optionalInt(obj, "succession_gap_count", 0),
    succession_gap_acknowledged: optionalBool(obj, "succession_gap_acknowledged", false),
    vision_gap_acknowledged: optionalBool(obj, "vision_gap_acknowledged", false),
    agent_advancement_count: optionalInt(obj, "agent_advancement_count", 0),
    total_frontier_advancement: optionalInt(obj, "total_frontier_advancement", 0),
    acceptance_gap_count: optionalInt(obj, "acceptance_gap_count", 0),
    selectable_frontier_advancement: optionalInt(obj, "selectable_frontier_advancement", 0),
    outcome_checkpoint_replan_required: optionalBool(
      obj,
      "outcome_checkpoint_replan_required",
      false,
    ),
    long_todo_chain_triggered: optionalBool(obj, "long_todo_chain_triggered", false),
    current_agent_blocker_count: optionalInt(obj, "current_agent_blocker_count", 0),
    capability_gap_pending: optionalBool(obj, "capability_gap_pending", false),
    monitor_no_change_streak_triggered: optionalBool(
      obj,
      "monitor_no_change_streak_triggered",
      false,
    ),
    monitor_only_lane: optionalBool(obj, "monitor_only_lane", false),
    monitor_count: optionalInt(obj, "monitor_count", 0),
    monitor_due_count: optionalInt(obj, "monitor_due_count", 0),
    monitor_schedule_gap_count: optionalInt(obj, "monitor_schedule_gap_count", 0),
    future_monitor_schedule_present: optionalBool(
      obj,
      "future_monitor_schedule_present",
      false,
    ),
    monitor_lane_semantically_valid: optionalBool(
      obj,
      "monitor_lane_semantically_valid",
      true,
    ),
  };
}

/** Select the first matching goal-frontier rule in policy order. */
export function selectGoalFrontierReplanRule(rawFacts: unknown): JsonObject {
  const facts = decodeFacts(rawFacts);
  // A lifecycle-ready successor is not yet selectable. A verified intake
  // still needs one decision when the current work is held.
  const intakeDue = facts.idle_delegation && facts.acceptance_gap_count > 0 && !facts.vision_gap_acknowledged;
  const orderedRules: ReadonlyArray<readonly [string, boolean, boolean, string]> = [
    [
      "existing_obligation",
      facts.existing_replan_required,
      false,
      "an existing scoped obligation remains authoritative",
    ],
    [
      "blocking_handoff_gate",
      facts.blocking_handoff_gate_count > 0,
      false,
      "a blocking handoff gate owns the next transition",
    ],
    [
      "ready_deferred_successor",
      facts.ready_deferred_successor_count > 0 && !facts.successor_vision_required && !intakeDue,
      false,
      "a deferred successor is already runnable",
    ],
    [
      "open_user_todo",
      facts.blocking_user_open_count > 0,
      false,
      "open blocking user work owns the frontier",
    ],
    [
      "todo_succession_gap",
      facts.succession_gap_count > 0 &&
        facts.agent_advancement_count === 0 &&
        facts.total_frontier_advancement === 0 &&
        !facts.succession_gap_acknowledged,
      true,
      "completed advancement work lacks a successor or no-followup rationale",
    ],
    [
      "vision_acceptance_gap",
      facts.acceptance_gap_count > 0 &&
        !facts.vision_gap_acknowledged &&
        (intakeDue || facts.successor_vision_required ||
          facts.outcome_checkpoint_replan_required ||
          facts.selectable_frontier_advancement === 0),
      true,
      "the scoped vision gap lacks a fresh evidence-linked outcome " +
        "checkpoint or satisfying runnable frontier",
    ],
    [
      "long_todo_chain",
      facts.long_todo_chain_triggered,
      true,
      "the selectable todo chain crossed the bounded replan threshold",
    ],
    [
      "current_agent_blocker",
      facts.current_agent_blocker_count > 0,
      false,
      "an explicit current-agent blocker owns the empty frontier",
    ],
    [
      "capability_evidence_gap",
      facts.capability_gap_pending && facts.selectable_frontier_advancement === 0,
      true,
      "a caller-owned evidence gap remains without selectable advancement",
    ],
    [
      "monitor_no_change_streak",
      facts.monitor_only_lane &&
        facts.monitor_count > 0 &&
        facts.monitor_no_change_streak_triggered,
      true,
      "the current agent monitor crossed the no-change replan threshold",
    ],
    [
      "user_action_owns_empty_frontier",
      facts.user_open_count > 0 && facts.total_frontier_advancement === 0,
      false,
      "open user-owned work owns the empty frontier",
    ],
    [
      "not_monitor_only",
      !facts.monitor_only_lane,
      false,
      "the selected lane is not monitor-only",
    ],
    [
      "no_open_monitor",
      facts.monitor_count <= 0,
      false,
      "no open monitor remains",
    ],
    [
      "advancement_remains",
      facts.agent_advancement_count > 0 || facts.total_frontier_advancement > 0,
      false,
      "advancement work remains on the frontier",
    ],
    [
      "due_monitor_execution",
      facts.monitor_due_count > 0 &&
        facts.monitor_schedule_gap_count === 0 &&
        facts.monitor_lane_semantically_valid,
      false,
      "a scheduled monitor is due and remains executable",
    ],
    [
      "future_monitor_wait",
      facts.future_monitor_schedule_present &&
        facts.monitor_due_count === 0 &&
        facts.monitor_schedule_gap_count === 0 &&
        facts.monitor_lane_semantically_valid,
      false,
      "the monitor-only lane has a valid future schedule and should wait quietly",
    ],
    [
      "monitor_frontier_exhausted",
      true,
      true,
      "only monitor work remains on an empty advancement frontier",
    ],
  ];

  for (const [rule, matches, derivesObligation, reason] of orderedRules) {
    if (matches) {
      return {
        schema_version: GOAL_FRONTIER_REPLAN_RULE_DECISION_SCHEMA_VERSION,
        rule,
        rule_index: RULE_INDEX_BY_NAME.get(rule)!,
        derives_obligation: derivesObligation,
        reason,
      };
    }
  }
  throw new EffectRuntimeRequestError("goal-frontier replan rules must have a terminal rule");
}

function isPythonTruthy(value: unknown): boolean {
  if (value === null || value === undefined || value === false || value === 0 || value === "") {
    return false;
  }
  if (Array.isArray(value)) return value.length > 0;
  if (typeof value === "object") return Object.keys(value as Record<string, unknown>).length > 0;
  return true;
}

function pythonTruthyString(value: unknown): string {
  if (!isPythonTruthy(value)) return "";
  if (value === true) return "True";
  return String(value);
}

function addTodoAction(priority: string, text: string): JsonObject {
  return { action: "add", role: "agent", priority, text };
}

function buildFrontierObligation(params: {
  stallThreshold: number;
  triggerCount: number;
  triggers: JsonObject[];
  guidanceActions: string[];
  todoActions: JsonObject[];
  stopSubject: string;
  recommendedAction: string;
  agentId?: string | null;
  includeAgentId?: boolean;
  rearmedAfterObligationId?: string | null;
  extraFields?: JsonObject | null;
}): JsonObject {
  const payload: JsonObject = {
    schema_version: AUTONOMOUS_REPLAN_OBLIGATION_SCHEMA_VERSION,
    required: true,
    stall_threshold: params.stallThreshold,
    trigger_count: params.triggerCount,
    triggers: params.triggers,
    guidance_actions: params.guidanceActions,
    todo_actions: params.todoActions,
    stop_condition: `stop if ${params.stopSubject} ${STOP_CONDITION_SUFFIX}`,
    recommended_action: params.recommendedAction,
  };
  const agentId = params.agentId ?? null;
  if (params.includeAgentId || agentId !== null) {
    payload.agent_id = agentId;
  }
  if (params.extraFields && Object.keys(params.extraFields).length > 0) {
    Object.assign(payload, params.extraFields);
  }
  if (
    params.rearmedAfterObligationId !== undefined &&
    params.rearmedAfterObligationId !== null
  ) {
    payload.rearmed_after_obligation_id = params.rearmedAfterObligationId;
  }
  return ensureReplanNoveltyPolicy(payload);
}

function acknowledgedReplanObligationId(ack: JsonObject | null): string | null {
  if (!ack) return null;
  const rawDelta = ack.semantic_delta;
  const delta = isPlainObject(rawDelta) ? rawDelta : null;
  if (!delta) return null;
  return normalizeReplanObligationId(delta.obligation_id);
}

function decodeObjectList(value: unknown, label: string): JsonObject[] {
  if (value === undefined || value === null) return [];
  if (!Array.isArray(value)) {
    throw new EffectRuntimeRequestError(`${label} must be an array`);
  }
  return value.map((entry, idx) => requireJsonObject(entry, `${label}[${idx}]`));
}

function decodeOptionalObject(value: unknown, label: string): JsonObject | null {
  if (value === undefined || value === null) return null;
  return requireJsonObject(value, label);
}

function decodeOptionalAgentId(value: unknown): string | null {
  if (value === undefined || value === null) return null;
  if (typeof value !== "string") {
    throw new EffectRuntimeRequestError("agent_id must be a string or null");
  }
  return value;
}

function canonicalStructKey(value: JsonObject): string {
  return JSON.stringify(canonicalAuthorityJson(value));
}

function buildTodoSuccessionGapObligation(
  agentId: string | null,
  successionGapItems: JsonObject[],
): JsonObject {
  const settlementItems = successionGapItems.slice(0, 3);
  const settlementTodoIds: string[] = [];
  for (const item of settlementItems) {
    const tid = pythonTruthyString(item.todo_id).trim();
    if (tid) settlementTodoIds.push(tid);
  }
  const triggers: JsonObject[] = settlementItems.map((item) => {
    const textVal = isPythonTruthy(item.text)
      ? item.text
      : isPythonTruthy(item.title)
        ? item.title
        : "completed advancement needs a successor or no-followup rationale";
    return {
      kind: TODO_SUCCESSION_GAP_TRIGGER,
      section: "agent_todo_summary.todo_succession_warning",
      todo_id: item.todo_id ?? null,
      text: textVal as JsonValue,
      agent_id: agentId,
      claimed_by: item.claimed_by ?? null,
      completion_turn_key: item.completion_turn_key ?? null,
    };
  });
  return buildFrontierObligation({
    agentId,
    includeAgentId: true,
    stallThreshold: 1,
    triggerCount: successionGapItems.length,
    triggers,
    guidanceActions: ["record_no_followup", "link_successor", "create_successor"],
    todoActions: [
      {
        action: "settle",
        role: "agent",
        priority: "P0",
        todo_ids: settlementTodoIds,
        text:
          "settle the completed scope using its original completion identity, or " +
          "record a genuine dependency on the mutable successor; do not update terminal links",
      },
      addTodoAction(
        "P0",
        "create a typed runnable successor only when concrete technical or validation work remains",
      ),
    ],
    stopSubject: "the successor decision",
    recommendedAction:
      `settle the exact completed Todo(s) ${settlementTodoIds.join(", ")} through ` +
      "loopx todo complete --no-follow-up with the original completion identity " +
      "when no follow-up remains in that scope. Independent open/deferred work " +
      "remains active. For genuine dependent work, record its real readiness " +
      "dependency on the mutable successor, preserving gates; never add links to " +
      "a terminal Todo; do not invent a user gate or lifecycle-only filler Todo",
    extraFields: {
      resolution_mode: TODO_LIFECYCLE_SETTLEMENT_RESOLUTION_MODE,
      satisfying_semantic_outcomes: ["new_runnable_successor"],
    },
  });
}

function buildVisionAcceptanceGapObligation(
  agentId: string | null,
  compactAcceptanceGaps: JsonObject[],
  latestReplanAck: JsonObject | null,
  priorRearmAck: JsonObject | null,
): JsonObject {
  const acceptanceHeld = compactAcceptanceGaps.some(
    (gap) => typeof gap.kind === "string" && GOAL_ACCEPTANCE_HOLD_TRIGGERS.has(gap.kind),
  );
  const triggerGaps: JsonObject[] = compactAcceptanceGaps.slice(0, 3);
  const triggerKeys = new Set(triggerGaps.map(canonicalStructKey));

  // Preserve the exact outcome and delegation revisions when the bounded
  // detail slots are already filled by other acceptance gaps.
  for (const kind of ["goal_outcome_uncovered", "unlinked_incoming_delegation"]) {
    const checkpoint = compactAcceptanceGaps.find(
      (gap) => gap.kind === kind && (gap.agent_id ?? null) === agentId,
    );
    if (checkpoint !== undefined) {
      const key = canonicalStructKey(checkpoint);
      if (!triggerKeys.has(key)) {
        triggerGaps.push(checkpoint);
        triggerKeys.add(key);
      }
    }
  }

  const triggers: JsonObject[] = triggerGaps.map((gap) => {
    const entry: JsonObject = {
      kind: isPythonTruthy(gap.kind) ? (gap.kind as JsonValue) : VISION_ACCEPTANCE_GAP_TRIGGER,
      section: "goal_frontier_projection.acceptance_gaps",
      text: isPythonTruthy(gap.replan_trigger_summary)
        ? (gap.replan_trigger_summary as JsonValue)
        : "bounded agent vision reports an open acceptance gap",
      agent_id: agentId,
      acceptance_summary: gap.acceptance_summary ?? null,
      advancement_policy: gap.advancement_policy ?? null,
    };
    for (const key of VISION_GAP_COPY_KEYS) {
      const val = gap[key];
      if (val !== undefined && val !== null) {
        entry[key] = val;
      }
    }
    return entry;
  });

  // Preserve the multiplicity of represented gap kinds without copying
  // private descriptions or treating unseen kinds as reviewed.
  const omittedCounts: JsonObject = {};
  if (
    triggerGaps.length < compactAcceptanceGaps.length &&
    compactAcceptanceGaps.every(
      (gap) =>
        (gap.agent_id ?? null) === agentId &&
        (gap.progress_baseline ?? null) === null &&
        (gap.progress_window ?? null) === null,
    )
  ) {
    const kinds = new Map<string, number>();
    for (const gap of compactAcceptanceGaps) {
      const k = isPythonTruthy(gap.kind)
        ? String(gap.kind)
        : VISION_ACCEPTANCE_GAP_TRIGGER;
      kinds.set(k, (kinds.get(k) ?? 0) + 1);
    }
    const visible = new Map<string, number>();
    for (const trigger of triggers) {
      const k = String(trigger.kind);
      visible.set(k, (visible.get(k) ?? 0) + 1);
    }
    const sameKeys =
      kinds.size === visible.size &&
      Array.from(kinds.keys()).every((k) => visible.has(k));
    if (sameKeys) {
      for (const [k, count] of kinds.entries()) {
        const diff = count - (visible.get(k) ?? 0);
        if (diff > 0) {
          omittedCounts[k] = diff;
        }
      }
    }
  }

  const hints: string[] = [];
  for (const gap of compactAcceptanceGaps) {
    if (isPythonTruthy(gap.resolution_hint)) {
      hints.push(String(gap.resolution_hint));
    }
  }
  const recommendedAction =
    hints.length === compactAcceptanceGaps.length
      ? hints.join(" ")
      : "run a bounded vision-gap replan before another quiet poll: create " +
        "successor work, update the agent vision, record evidence gap, or record no-follow-up";

  const rearmSource =
    latestReplanAck && Object.keys(latestReplanAck).length > 0
      ? latestReplanAck
      : priorRearmAck;

  return buildFrontierObligation({
    agentId,
    includeAgentId: true,
    stallThreshold: 1,
    triggerCount: compactAcceptanceGaps.length,
    triggers,
    guidanceActions: acceptanceHeld
      ? ["inspect_acceptance_binding", "select_eligible_successor", "record_evidence_gap"]
      : ["create_successor", "update_agent_vision", "record_evidence_gap", "record_no_followup"],
    todoActions: acceptanceHeld
      ? []
      : [
          addTodoAction(
            "P0",
            "run a bounded vision-gap replan: create the next runnable " +
              "advancement todo or record an explicit no-follow-up rationale",
          ),
        ],
    stopSubject: "the gap",
    recommendedAction,
    extraFields:
      Object.keys(omittedCounts).length > 0
        ? { omitted_trigger_kind_counts: omittedCounts }
        : null,
    rearmedAfterObligationId: acknowledgedReplanObligationId(rearmSource),
  });
}

function isInt(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value);
}

/** Build the autonomous replan obligation payload for a deriving frontier rule. */
export function buildRuleReplanObligation(rawParams: unknown): JsonObject | null {
  const params = requireJsonObject(rawParams, "replan rule obligation params");
  const rule = requireNonEmptyString(params.rule, "rule");
  if (!RULE_INDEX_BY_NAME.has(rule)) {
    throw new EffectRuntimeRequestError(`unsupported goal-frontier replan rule: ${rule}`);
  }
  const agentId = decodeOptionalAgentId(params.agent_id);

  if (rule === "capability_evidence_gap") {
    return decodeOptionalObject(params.capability_obligation, "capability_obligation");
  }
  if (rule === "todo_succession_gap") {
    const items = decodeObjectList(params.succession_gap_items, "succession_gap_items");
    return buildTodoSuccessionGapObligation(agentId, items);
  }
  if (rule === "vision_acceptance_gap") {
    const gaps = decodeObjectList(params.compact_acceptance_gaps, "compact_acceptance_gaps");
    const latestAck = decodeOptionalObject(params.latest_replan_ack, "latest_replan_ack");
    const priorAck = decodeOptionalObject(params.prior_rearm_ack, "prior_rearm_ack");
    return buildVisionAcceptanceGapObligation(agentId, gaps, latestAck, priorAck);
  }
  if (rule === "long_todo_chain") {
    const obs = decodeOptionalObject(params.long_chain_observation, "long_chain_observation");
    const ack = decodeOptionalObject(params.long_chain_ack_decision, "long_chain_ack_decision");
    if (!obs || !ack) {
      throw new EffectRuntimeRequestError(
        "long_todo_chain obligation requires long_chain_observation and long_chain_ack_decision",
      );
    }
    const trigger = requireJsonObject(obs.trigger, "long_chain_observation.trigger");
    const obsThreshold = requireInteger(obs.threshold, "long_chain_observation.threshold");
    const obsTriggerCount = requireInteger(
      obs.trigger_count,
      "long_chain_observation.trigger_count",
    );
    const rawThreshold = trigger.threshold;
    const rawCount = trigger.trigger_count;
    const rearmedAfter =
      ack.rearmed_after_obligation_id === undefined ||
      ack.rearmed_after_obligation_id === null
        ? null
        : requireNonEmptyString(
            ack.rearmed_after_obligation_id,
            "long_chain_ack_decision.rearmed_after_obligation_id",
          );
    return buildFrontierObligation({
      agentId,
      includeAgentId: true,
      stallThreshold: isInt(rawThreshold) ? rawThreshold : obsThreshold,
      triggerCount: isInt(rawCount) ? rawCount : obsTriggerCount,
      triggers: [
        {
          kind: LONG_TODO_CHAIN_TRIGGER,
          section: "agent_todo_summary",
          text:
            "current agent lane has a long claimed todo chain; " +
            "run a vision checkpoint/replan before continuing linearly",
          ...trigger,
        },
      ],
      guidanceActions: [
        "use_replan_context",
        "run_bounded_public_research_if_local_evidence_is_missing",
        "group_or_prune_todo_chain",
        "update_agent_vision",
        "create_successor",
      ],
      todoActions: [],
      stopSubject: "pruning or external research",
      recommendedAction:
        "run a bounded long-chain vision replan before continuing a 15+ " +
        "todo lane: read evidence, use public research if local evidence " +
        "is weak, group/prune work, and record an evidence-linked vision " +
        "path through replan_action_packet.writeback_contract using the " +
        "current Turn settlement binding; retain existing runnable work " +
        "when appropriate instead of adding a Todo whose only action is replan",
      rearmedAfterObligationId: rearmedAfter,
    });
  }
  if (rule === "monitor_no_change_streak") {
    const trigger = decodeOptionalObject(
      params.monitor_no_change_trigger,
      "monitor_no_change_trigger",
    );
    if (!trigger) {
      throw new EffectRuntimeRequestError(
        "monitor_no_change_streak obligation requires monitor_no_change_trigger",
      );
    }
    return buildFrontierObligation({
      agentId,
      includeAgentId: true,
      stallThreshold: MONITOR_NO_CHANGE_STREAK_THRESHOLD,
      triggerCount: 1,
      triggers: [trigger],
      guidanceActions: [
        "set_watch_expiry",
        "write_blocker",
        "supersede_monitor",
        "create_successor",
      ],
      todoActions: [
        addTodoAction(
          "P1",
          "resolve the stalled monitor lane with an expiry, blocker, supersede transition, or runnable successor",
        ),
      ],
      stopSubject: "the replan",
      recommendedAction:
        "resolve the current agent's stalled monitor lane before another " +
        "quiet poll: set an expiry, write a blocker, supersede the monitor, " +
        "or create runnable successor work",
    });
  }
  if (rule === "monitor_frontier_exhausted") {
    const agentCounts = decodeOptionalObject(params.agent_counts, "agent_counts") ?? {};
    const openCount = agentCounts.open !== undefined ? requireInteger(agentCounts.open, "agent_counts.open") : 0;
    const monitorCount =
      agentCounts.monitor !== undefined
        ? requireInteger(agentCounts.monitor, "agent_counts.monitor")
        : 0;
    const futureSchedulePresent =
      params.future_schedule_present !== undefined
        ? requireBoolean(params.future_schedule_present, "future_schedule_present")
        : false;
    return buildFrontierObligation({
      stallThreshold: 1,
      triggerCount: 1,
      triggers: [
        {
          kind: FRONTIER_EXHAUSTED_MONITOR_TRIGGER,
          section: "goal_frontier_projection",
          text:
            "current goal frontier has no current, unclaimed, or other-agent " +
            "advancement todo while only monitor work remains",
          agent_id: agentId,
          agent_open_count: openCount,
          agent_monitor_open_count: monitorCount,
          future_monitor_schedule_present: futureSchedulePresent,
        },
      ],
      guidanceActions: [
        "create_successor",
        "supersede_monitor",
        "set_watch_expiry",
        "record_no_followup",
      ],
      todoActions: [
        addTodoAction(
          "P1",
          "run a compact goal-frontier replan: create a successor runnable " +
            "todo, supersede stale monitor work, set watch-lane expiry, or " +
            "record an explicit no-follow-up rationale",
        ),
      ],
      stopSubject: "the replan",
      recommendedAction:
        "run a bounded goal-frontier replan before another monitor-only quiet " +
        "poll: create successor work, supersede the monitor lane, set an expiry, " +
        "or record an evidence-backed no-follow-up outcome",
    });
  }
  throw new EffectRuntimeRequestError(
    `goal-frontier replan rule does not derive an obligation: ${rule}`,
  );
}

function evaluate(request: JsonObject): JsonObject {
  const decision = selectGoalFrontierReplanRule(request.facts);
  const obligation = decision.derives_obligation === true
    ? buildRuleReplanObligation({ ...request, rule: decision.rule }) : null;
  return {schema_version: GOAL_FRONTIER_REPLAN_RULE_POLICY_RESULT_SCHEMA, decision, obligation};
}

// Reuse the live rule order and builders. Only ACK coverage, rearming and the
// resulting digest can change between predecessors of this one receipt.
function matchReceipt(request: JsonObject): JsonObject | null {
  const selected = requireNonEmptyString(request.obligation_id, "obligation_id");
  const facts = requireJsonObject(request.facts, "facts");
  const gaps = decodeObjectList(request.compact_acceptance_gaps, "compact_acceptance_gaps");
  const chain = decodeOptionalObject(request.long_chain_observation, "long_chain_observation");
  if (!Array.isArray(request.source_acks)) throw new EffectRuntimeRequestError("expected receipt sources");
  for (const value of request.source_acks) {
    const ack = decodeOptionalObject(value, "source_ack");
    const vision = ack && gaps.length ? projectReplanSemantics({
      operation: "vision_ack", acceptance_gaps: gaps, ack, now: request.now,
      unbound_vision_observed_at: request.unbound_vision_observed_at,
    }) : null;
    const decision = chain && classifyLongChainAck(chain, ack);
    const {obligation} = evaluate({...request, latest_replan_ack: ack, long_chain_ack_decision: decision,
      facts: {...facts, vision_gap_acknowledged: vision?.acknowledged === true,
        long_todo_chain_triggered: decision?.acknowledged === false}});
    if (isPlainObject(obligation) && obligation.obligation_id === selected) return obligation;
  }
  return null;
}

export function evaluateGoalFrontierReplanRules(value: unknown): JsonObject {
  const request = requireJsonObject(value, "goal-frontier replan rules request");
  if (request.schema_version !== GOAL_FRONTIER_REPLAN_RULE_POLICY_REQUEST_SCHEMA) {
    throw new EffectRuntimeRequestError("goal-frontier replan rules schema mismatch");
  }
  const operation = requireNonEmptyString(request.operation, "operation");
  if (operation === "outcome_continuity") {
    const lanes = decodeObjectList(request.lanes, "lanes");
    return {
      schema_version: GOAL_FRONTIER_REPLAN_RULE_POLICY_RESULT_SCHEMA,
      projections: lanes.map(lane => projectOutcomeContinuity({
        ...lane, goal_id: request.goal_id, status_payload: request.status_payload, run: request.run,
      })),
    };
  }
  if (operation === "select") {
    return {
      schema_version: GOAL_FRONTIER_REPLAN_RULE_POLICY_RESULT_SCHEMA,
      decision: selectGoalFrontierReplanRule(request.facts),
    };
  }
  if (operation === "project_frontier") {
    return {
      schema_version: GOAL_FRONTIER_REPLAN_RULE_POLICY_RESULT_SCHEMA,
      projection: buildGoalFrontierProjection(request),
    };
  }
  if (operation === "build_obligation") {
    return {
      schema_version: GOAL_FRONTIER_REPLAN_RULE_POLICY_RESULT_SCHEMA,
      obligation: buildRuleReplanObligation(request),
    };
  }
  if (operation === "evaluate") return evaluate(request);
  if (operation === "match_receipt") {
    return {schema_version: GOAL_FRONTIER_REPLAN_RULE_POLICY_RESULT_SCHEMA, obligation: matchReceipt(request)};
  }
  throw new EffectRuntimeRequestError(
    `unsupported goal-frontier replan rules operation: ${operation}`,
  );
}
