import type { JsonObject } from "../../runtime_decode.ts";
import { EffectRuntimeRequestError } from "../../effect_runtime_errors.ts";
import { jsonObject, requireJsonObject } from "../../runtime_decode.ts";

type JsonValue = unknown;

export const AUTONOMOUS_REPLAN_OBLIGATION_SCHEMA_VERSION = "autonomous_replan_obligation_v0";
export const FRONTIER_EXHAUSTED_MONITOR_TRIGGER = "frontier_exhausted_monitor_lane";
export const TODO_SUCCESSION_GAP_TRIGGER = "completed_advancement_without_successor";
export const VISION_ACCEPTANCE_GAP_TRIGGER = "vision_acceptance_gap";
export const LONG_TODO_CHAIN_TRIGGER = "long_todo_chain";
export const MONITOR_NO_CHANGE_STREAK_THRESHOLD = 5;
export const TODO_LIFECYCLE_SETTLEMENT_RESOLUTION_MODE = "todo_lifecycle_settlement";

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

function asInt(value: unknown, fallback = 0): number {
  return typeof value === "number" && Number.isFinite(value) ? Math.trunc(value) : fallback;
}

function asBool(value: unknown, fallback = false): boolean {
  return typeof value === "boolean" ? value : fallback;
}

function asObjectList(value: unknown): JsonObject[] {
  if (!Array.isArray(value)) return [];
  return value.filter((item): item is JsonObject => jsonObject(item) !== null);
}

function addTodoAction(priority: string, text: string): JsonObject {
  return { action: "add", role: "agent", priority, text };
}

function buildFrontierObligationSpec(options: {
  stall_threshold: number;
  trigger_count: number;
  triggers: JsonObject[];
  guidance_actions: string[];
  todo_actions: JsonObject[];
  stop_subject: string;
  recommended_action: string;
  agent_id?: string | null;
  include_agent_id?: boolean;
  rearmed_after_obligation_id?: string | null;
  extra_fields?: JsonObject | null;
}): JsonObject {
  return {
    schema_version: AUTONOMOUS_REPLAN_OBLIGATION_SCHEMA_VERSION,
    agent_id: options.agent_id ?? null,
    include_agent_id: options.include_agent_id === true,
    stall_threshold: options.stall_threshold,
    trigger_count: options.trigger_count,
    triggers: options.triggers,
    guidance_actions: options.guidance_actions,
    todo_actions: options.todo_actions,
    stop_condition: `stop if ${options.stop_subject} ${STOP_CONDITION_SUFFIX}`,
    recommended_action: options.recommended_action,
    rearmed_after_obligation_id: options.rearmed_after_obligation_id ?? null,
    extra_fields: options.extra_fields ?? null,
  };
}

export function selectGoalFrontierReplanRule(value: unknown): JsonObject {
  const facts = requireJsonObject(value, "goal frontier replan facts");
  const existingReplanRequired = asBool(facts.existing_replan_required);
  const blockingHandoffGateCount = asInt(facts.blocking_handoff_gate_count);
  const readyDeferredSuccessorCount = asInt(facts.ready_deferred_successor_count);
  const successorVisionRequired = asBool(facts.successor_vision_required);
  const blockingUserOpenCount = asInt(facts.blocking_user_open_count);
  const userOpenCount = asInt(facts.user_open_count);
  const successionGapCount = asInt(facts.succession_gap_count);
  const successionGapAcknowledged = asBool(facts.succession_gap_acknowledged);
  const visionGapAcknowledged = asBool(facts.vision_gap_acknowledged);
  const agentAdvancementCount = asInt(facts.agent_advancement_count);
  const totalFrontierAdvancement = asInt(facts.total_frontier_advancement);
  const acceptanceGapCount = asInt(facts.acceptance_gap_count);
  const selectableFrontierAdvancement = asInt(facts.selectable_frontier_advancement);
  const outcomeCheckpointReplanRequired = asBool(facts.outcome_checkpoint_replan_required);
  const longTodoChainTriggered = asBool(facts.long_todo_chain_triggered);
  const currentAgentBlockerCount = asInt(facts.current_agent_blocker_count);
  const capabilityGapPending = asBool(facts.capability_gap_pending);
  const monitorNoChangeStreakTriggered = asBool(facts.monitor_no_change_streak_triggered);
  const monitorOnlyLane = asBool(facts.monitor_only_lane);
  const monitorCount = asInt(facts.monitor_count);
  const monitorDueCount = asInt(facts.monitor_due_count);
  const monitorScheduleGapCount = asInt(facts.monitor_schedule_gap_count);
  const futureMonitorSchedulePresent = asBool(facts.future_monitor_schedule_present);
  const monitorLaneSemanticallyValid = asBool(facts.monitor_lane_semantically_valid, true);

  const orderedRules: Array<[string, boolean, boolean, string]> = [
    [
      "existing_obligation",
      existingReplanRequired,
      false,
      "an existing scoped obligation remains authoritative",
    ],
    [
      "blocking_handoff_gate",
      blockingHandoffGateCount > 0,
      false,
      "a blocking handoff gate owns the next transition",
    ],
    [
      "ready_deferred_successor",
      readyDeferredSuccessorCount > 0 && !successorVisionRequired,
      false,
      "a deferred successor is already runnable",
    ],
    [
      "open_user_todo",
      blockingUserOpenCount > 0,
      false,
      "open blocking user work owns the frontier",
    ],
    [
      "todo_succession_gap",
      successionGapCount > 0 &&
        agentAdvancementCount === 0 &&
        totalFrontierAdvancement === 0 &&
        !successionGapAcknowledged,
      true,
      "completed advancement work lacks a successor or no-followup rationale",
    ],
    [
      "vision_acceptance_gap",
      acceptanceGapCount > 0 &&
        !visionGapAcknowledged &&
        (successorVisionRequired ||
          outcomeCheckpointReplanRequired ||
          selectableFrontierAdvancement === 0),
      true,
      "the scoped vision gap lacks a fresh evidence-linked outcome checkpoint or satisfying runnable frontier",
    ],
    [
      "long_todo_chain",
      longTodoChainTriggered,
      true,
      "the selectable todo chain crossed the bounded replan threshold",
    ],
    [
      "current_agent_blocker",
      currentAgentBlockerCount > 0,
      false,
      "an explicit current-agent blocker owns the empty frontier",
    ],
    [
      "capability_evidence_gap",
      capabilityGapPending && selectableFrontierAdvancement === 0,
      true,
      "a caller-owned evidence gap remains without selectable advancement",
    ],
    [
      "monitor_no_change_streak",
      monitorOnlyLane && monitorCount > 0 && monitorNoChangeStreakTriggered,
      true,
      "the current agent monitor crossed the no-change replan threshold",
    ],
    [
      "user_action_owns_empty_frontier",
      userOpenCount > 0 && totalFrontierAdvancement === 0,
      false,
      "open user-owned work owns the empty frontier",
    ],
    [
      "not_monitor_only",
      !monitorOnlyLane,
      false,
      "the selected lane is not monitor-only",
    ],
    [
      "no_open_monitor",
      monitorCount <= 0,
      false,
      "no open monitor remains",
    ],
    [
      "advancement_remains",
      agentAdvancementCount > 0 || totalFrontierAdvancement > 0,
      false,
      "advancement work remains on the frontier",
    ],
    [
      "due_monitor_execution",
      monitorDueCount > 0 && monitorScheduleGapCount === 0 && monitorLaneSemanticallyValid,
      false,
      "a scheduled monitor is due and remains executable",
    ],
    [
      "future_monitor_wait",
      futureMonitorSchedulePresent &&
        monitorDueCount === 0 &&
        monitorScheduleGapCount === 0 &&
        monitorLaneSemanticallyValid,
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
      return { rule, derives_obligation: derivesObligation, reason };
    }
  }
  throw new EffectRuntimeRequestError("goal-frontier replan rules must have a terminal rule");
}

function buildTodoSuccessionGapSpec(
  agentId: string | null,
  successionGapItems: readonly JsonObject[],
): JsonObject {
  const settlementItems = successionGapItems.slice(0, 3);
  const settlementTodoIds = settlementItems
    .map((item) => String(item.todo_id ?? "").trim())
    .filter((tid) => tid.length > 0);
  const triggers: JsonObject[] = settlementItems.map((item) => ({
    kind: TODO_SUCCESSION_GAP_TRIGGER,
    section: "agent_todo_summary.todo_succession_warning",
    todo_id: (item.todo_id ?? null) as JsonValue,
    text: (item.text ||
      item.title ||
      "completed advancement needs a successor or no-followup rationale") as JsonValue,
    agent_id: agentId,
    claimed_by: (item.claimed_by ?? null) as JsonValue,
    completion_turn_key: (item.completion_turn_key ?? null) as JsonValue,
  }));
  return buildFrontierObligationSpec({
    agent_id: agentId,
    include_agent_id: true,
    stall_threshold: 1,
    trigger_count: successionGapItems.length,
    triggers,
    guidance_actions: ["record_no_followup", "link_successor", "create_successor"],
    todo_actions: [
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
    stop_subject: "the successor decision",
    recommended_action:
      `settle the exact completed Todo(s) ${settlementTodoIds.join(", ")} through ` +
      "loopx todo complete --no-follow-up with the original completion identity " +
      "when no follow-up remains in that scope. Independent open/deferred work " +
      "remains active. For genuine dependent work, record its real readiness " +
      "dependency on the mutable successor, preserving gates; never add links to " +
      "a terminal Todo; do not invent a user gate or lifecycle-only filler Todo",
    extra_fields: {
      resolution_mode: TODO_LIFECYCLE_SETTLEMENT_RESOLUTION_MODE,
      satisfying_semantic_outcomes: ["new_runnable_successor"],
    },
  });
}

function buildVisionAcceptanceGapSpec(
  agentId: string | null,
  compactAcceptanceGaps: readonly JsonObject[],
  rearmedAfterObligationId: string | null,
): JsonObject {
  const acceptanceHeld = compactAcceptanceGaps.some(
    (gap) => typeof gap.kind === "string" && GOAL_ACCEPTANCE_HOLD_TRIGGERS.has(gap.kind),
  );
  const triggerGaps: JsonObject[] = compactAcceptanceGaps.slice(0, 3);
  for (const kind of ["goal_outcome_uncovered", "unlinked_incoming_delegation"] as const) {
    const checkpoint = compactAcceptanceGaps.find(
      (gap) => gap.kind === kind && (gap.agent_id ?? null) === agentId,
    );
    if (checkpoint && !triggerGaps.includes(checkpoint)) {
      triggerGaps.push(checkpoint);
    }
  }
  const triggers: JsonObject[] = triggerGaps.map((gap) => {
    const entry: JsonObject = {
      kind: (gap.kind || VISION_ACCEPTANCE_GAP_TRIGGER) as JsonValue,
      section: "goal_frontier_projection.acceptance_gaps",
      text: (gap.replan_trigger_summary ||
        "bounded agent vision reports an open acceptance gap") as JsonValue,
      agent_id: agentId,
      acceptance_summary: (gap.acceptance_summary ?? null) as JsonValue,
      advancement_policy: (gap.advancement_policy ?? null) as JsonValue,
    };
    for (const key of VISION_GAP_COPY_KEYS) {
      if (gap[key] !== undefined && gap[key] !== null) {
        entry[key] = gap[key];
      }
    }
    return entry;
  });

  const omittedCounts: Record<string, number> = {};
  if (
    triggerGaps.length < compactAcceptanceGaps.length &&
    compactAcceptanceGaps.every(
      (gap) =>
        (gap.agent_id ?? null) === agentId &&
        (gap.progress_baseline === undefined || gap.progress_baseline === null) &&
        (gap.progress_window === undefined || gap.progress_window === null),
    )
  ) {
    const allCounts = new Map<string, number>();
    for (const gap of compactAcceptanceGaps) {
      const k = String(gap.kind || VISION_ACCEPTANCE_GAP_TRIGGER);
      allCounts.set(k, (allCounts.get(k) ?? 0) + 1);
    }
    const visibleCounts = new Map<string, number>();
    for (const trigger of triggers) {
      const k = String(trigger.kind);
      visibleCounts.set(k, (visibleCounts.get(k) ?? 0) + 1);
    }
    if (
      allCounts.size === visibleCounts.size &&
      [...allCounts.keys()].every((k) => visibleCounts.has(k))
    ) {
      for (const [k, total] of allCounts.entries()) {
        const diff = total - (visibleCounts.get(k) ?? 0);
        if (diff > 0) omittedCounts[k] = diff;
      }
    }
  }

  const hints = compactAcceptanceGaps
    .filter((gap) => Boolean(gap.resolution_hint))
    .map((gap) => String(gap.resolution_hint));
  const recommendedAction =
    hints.length === compactAcceptanceGaps.length
      ? hints.join(" ")
      : "run a bounded vision-gap replan before another quiet poll: create " +
        "successor work, update the agent vision, record evidence gap, or record no-follow-up";

  return buildFrontierObligationSpec({
    agent_id: agentId,
    include_agent_id: true,
    stall_threshold: 1,
    trigger_count: compactAcceptanceGaps.length,
    triggers,
    guidance_actions: acceptanceHeld
      ? ["inspect_acceptance_binding", "select_eligible_successor", "record_evidence_gap"]
      : ["create_successor", "update_agent_vision", "record_evidence_gap", "record_no_followup"],
    todo_actions: acceptanceHeld
      ? []
      : [
          addTodoAction(
            "P0",
            "run a bounded vision-gap replan: create the next runnable " +
              "advancement todo or record an explicit no-follow-up rationale",
          ),
        ],
    stop_subject: "the gap",
    recommended_action: recommendedAction,
    extra_fields:
      Object.keys(omittedCounts).length > 0 ? { omitted_trigger_kind_counts: omittedCounts } : null,
    rearmed_after_obligation_id: rearmedAfterObligationId,
  });
}

export function buildGoalFrontierRuleObligationSpec(value: unknown): JsonObject {
  const input = requireJsonObject(value, "goal frontier rule obligation request");
  const rule = typeof input.rule === "string" ? input.rule : "";
  const agentId = typeof input.agent_id === "string" ? input.agent_id : null;

  if (rule === "capability_evidence_gap") {
    return { kind: "passthrough", payload: (input.capability_obligation ?? null) as JsonValue };
  }
  if (rule === "todo_succession_gap") {
    return {
      kind: "spec",
      spec: buildTodoSuccessionGapSpec(agentId, asObjectList(input.succession_gap_items)),
    };
  }
  if (rule === "vision_acceptance_gap") {
    const rearmedId =
      typeof input.vision_rearmed_after_obligation_id === "string"
        ? input.vision_rearmed_after_obligation_id
        : null;
    return {
      kind: "spec",
      spec: buildVisionAcceptanceGapSpec(
        agentId,
        asObjectList(input.compact_acceptance_gaps),
        rearmedId,
      ),
    };
  }
  if (rule === "long_todo_chain") {
    const obs = requireJsonObject(input.long_chain_observation, "long_chain_observation");
    const trigger = jsonObject(obs.trigger) ?? {};
    const threshold =
      typeof trigger.threshold === "number" && Number.isInteger(trigger.threshold)
        ? trigger.threshold
        : asInt(obs.threshold);
    const triggerCount =
      typeof trigger.trigger_count === "number" && Number.isInteger(trigger.trigger_count)
        ? trigger.trigger_count
        : asInt(obs.trigger_count);
    const rearmedId =
      typeof input.long_chain_rearmed_after_obligation_id === "string"
        ? input.long_chain_rearmed_after_obligation_id
        : null;
    return {
      kind: "spec",
      spec: buildFrontierObligationSpec({
        agent_id: agentId,
        include_agent_id: true,
        stall_threshold: threshold,
        trigger_count: triggerCount,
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
        guidance_actions: [
          "use_replan_context",
          "run_bounded_public_research_if_local_evidence_is_missing",
          "group_or_prune_todo_chain",
          "update_agent_vision",
          "create_successor",
        ],
        todo_actions: [],
        stop_subject: "pruning or external research",
        recommended_action:
          "run a bounded long-chain vision replan before continuing a 15+ " +
          "todo lane: read evidence, use public research if local evidence " +
          "is weak, group/prune work, and record an evidence-linked vision " +
          "path through replan_action_packet.writeback_contract using the " +
          "current Turn settlement binding; retain existing runnable work " +
          "when appropriate instead of adding a Todo whose only action is replan",
        rearmed_after_obligation_id: rearmedId,
      }),
    };
  }
  if (rule === "monitor_no_change_streak") {
    const trigger = requireJsonObject(
      input.monitor_no_change_trigger,
      "monitor_no_change_trigger",
    );
    const triggerThreshold =
      typeof trigger.threshold === "number" &&
      Number.isInteger(trigger.threshold) &&
      trigger.threshold >= 1
        ? trigger.threshold
        : MONITOR_NO_CHANGE_STREAK_THRESHOLD;
    return {
      kind: "spec",
      spec: buildFrontierObligationSpec({
        agent_id: agentId,
        include_agent_id: true,
        stall_threshold: triggerThreshold,
        trigger_count: 1,
        triggers: [trigger],
        guidance_actions: [
          "set_watch_expiry",
          "write_blocker",
          "supersede_monitor",
          "create_successor",
        ],
        todo_actions: [
          addTodoAction(
            "P1",
            "resolve the stalled monitor lane with an expiry, blocker, supersede transition, or runnable successor",
          ),
        ],
        stop_subject: "the replan",
        recommended_action:
          "resolve the current agent's stalled monitor lane before another " +
          "quiet poll: set an expiry, write a blocker, supersede the monitor, " +
          "or create runnable successor work",
      }),
    };
  }
  if (rule === "monitor_frontier_exhausted") {
    const agentCounts = jsonObject(input.agent_counts) ?? {};
    return {
      kind: "spec",
      spec: buildFrontierObligationSpec({
        stall_threshold: 1,
        trigger_count: 1,
        triggers: [
          {
            kind: FRONTIER_EXHAUSTED_MONITOR_TRIGGER,
            section: "goal_frontier_projection",
            text:
              "current goal frontier has no current, unclaimed, or other-agent " +
              "advancement todo while only monitor work remains",
            agent_id: agentId,
            agent_open_count: asInt(agentCounts.open),
            agent_monitor_open_count: asInt(agentCounts.monitor),
            future_monitor_schedule_present: asBool(input.future_schedule_present),
          },
        ],
        guidance_actions: [
          "create_successor",
          "supersede_monitor",
          "set_watch_expiry",
          "record_no_followup",
        ],
        todo_actions: [
          addTodoAction(
            "P1",
            "run a compact goal-frontier replan: create a successor runnable " +
              "todo, supersede stale monitor work, set watch-lane expiry, or " +
              "record an explicit no-follow-up rationale",
          ),
        ],
        stop_subject: "the replan",
        recommended_action:
          "run a bounded goal-frontier replan before another monitor-only quiet " +
          "poll: create successor work, supersede the monitor lane, set an expiry, " +
          "or record an evidence-backed no-follow-up outcome",
      }),
    };
  }
  throw new EffectRuntimeRequestError(`unsupported deriving goal-frontier replan rule: ${rule}`);
}
