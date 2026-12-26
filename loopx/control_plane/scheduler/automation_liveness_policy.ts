/** Single TypeScript owner for scheduler automation liveness policy. */
import {
  AGENT_SCOPE_FRONTIER_ACTIONS,
  AgentScopeFrontierAction,
} from "../agents/agent_scope_frontier.generated.ts";
import type {JsonObject} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {EffectiveAction} from "../quota/effective_action.generated.ts";

export const AUTOMATION_LIVENESS_REQUEST_SCHEMA =
  "scheduler_automation_liveness_request_v0";
export const AUTOMATION_LIVENESS_RESULT_SCHEMA =
  "scheduler_automation_liveness_result_v0";

const AUTOMATION_LIVENESS_OUTPUT_SCHEMA = "automation_liveness_v0";
const AGENT_SCOPE_FRONTIER_ACTION_SET: ReadonlySet<string> = new Set(
  AGENT_SCOPE_FRONTIER_ACTIONS,
);

function isRecord(value: unknown): value is JsonObject {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function pyTruthy(value: unknown): boolean {
  if (value === null || value === undefined) return false;
  if (typeof value === "boolean") return value;
  if (typeof value === "number") return value !== 0 && !Number.isNaN(value);
  if (typeof value === "string") return value.length > 0;
  if (Array.isArray(value)) return value.length > 0;
  if (typeof value === "object") return Object.keys(value).length > 0;
  return Boolean(value);
}

function pyStrOrEmpty(value: unknown): string {
  if (!pyTruthy(value)) return "";
  if (typeof value === "string") return value;
  if (typeof value === "boolean") return value ? "True" : "False";
  return String(value);
}

export function buildAutomationLiveness(payload: JsonObject): JsonObject {
  const heartbeatRecommendation = isRecord(payload.heartbeat_recommendation)
    ? payload.heartbeat_recommendation
    : {};
  const executionObligation = isRecord(payload.execution_obligation)
    ? payload.execution_obligation
    : {};
  const effectiveAction = pyStrOrEmpty(payload.effective_action);
  const recommendedMode = pyStrOrEmpty(
    heartbeatRecommendation.recommended_mode,
  );
  const mustAttemptWork = pyTruthy(executionObligation.must_attempt_work);

  const base: JsonObject = {
    schema_version: AUTOMATION_LIVENESS_OUTPUT_SCHEMA,
    keep_active: true,
    pause_allowed: false,
    pause_policy:
      "pause/delete only after a bounded self-repair or replan path is itself " +
      "stuck for two more eligible turns",
  };

  if (recommendedMode === "goal_stopped") {
    return {
      ...base,
      keep_active: false,
      pause_allowed: true,
      pause_policy:
        "pause or delete the recurring automation now; only an explicit " +
        "Goal lifecycle resume should recreate or resume it",
      automation_action: "stop_goal_stopped",
      reason: "Goal lifecycle is stopped by owner",
      next_trigger: "explicit Goal lifecycle resume",
      spend_policy: "no quota spend for stopped-Goal automation shutdown",
    };
  }
  if (recommendedMode === "quota_paused") {
    return {
      ...base,
      keep_active: false,
      pause_allowed: true,
      pause_policy:
        "pause or delete the recurring automation now; only an explicit " +
        "quota resume with quota.compute > 0 should recreate or resume it",
      automation_action: "stop_quota_paused",
      reason: "Goal-level compute quota is paused",
      next_trigger: "explicit quota resume with quota.compute > 0",
      spend_policy: "no quota spend for paused automation shutdown",
    };
  }
  if (recommendedMode === "host_turn_interrupted") {
    return {
      ...base,
      keep_active: false,
      pause_allowed: true,
      pause_policy:
        "pause or delete the recurring automation now; wait for an explicit " +
        "user message or heartbeat resume before continuing or recovering work",
      automation_action: "stop_host_turn_interrupted",
      reason: "previous Codex App turn was interrupted by Stop",
      next_trigger: "explicit user message or heartbeat resume",
      spend_policy: "no quota spend for host-interrupted automation shutdown",
    };
  }
  if (effectiveAction === EffectiveAction.AGENT_MONITOR_ONLY) {
    return {
      ...base,
      keep_active: true,
      pause_allowed: false,
      pause_policy:
        "keep a quiet monitor/reply poll; do not start advancement, " +
        "autonomous replan, repair, or fallback work until mode changes",
      automation_action: "keep_active_monitor_only",
      reason: "agent monitor-only mode suppresses advancement work",
      next_trigger:
        "due monitor, material monitor transition, verified direct operator " +
        "reply, or explicit work-mode change",
      spend_policy: "no quota spend without a validated material transition",
    };
  }
  if (effectiveAction === EffectiveAction.TERMINAL_NO_FOLLOWUP) {
    return {
      ...base,
      keep_active: false,
      pause_allowed: true,
      pause_policy:
        "pause or delete the recurring automation now; only an explicit " +
        "goal resume or new projected work should recreate it",
      automation_action: "stop_terminal_no_followup",
      reason:
        "validated closure evidence derives no-follow-up from complete todo " +
        "sources and an empty normalized frontier",
      next_trigger: "explicit goal resume or newly projected work",
      spend_policy: "no quota spend for terminal automation shutdown",
    };
  }
  if (effectiveAction === EffectiveAction.PEER_COORDINATION_BLOCKED) {
    return {
      ...base,
      automation_action: "keep_active_peer_coordination_backoff",
      reason:
        "peer coordination is recoverable from asynchronous peer, runtime, " +
        "configuration, or local-frontier changes",
      next_trigger:
        "peer activation capability, peer runtime readiness, coordinator " +
        "configuration, or newly projected local work",
      spend_policy:
        "no quota spend while explicit peer coordination is blocked",
    };
  }
  if (
    effectiveAction === EffectiveAction.MONITOR_QUIET_SKIP ||
    recommendedMode === "monitor_quiet_until_material_transition"
  ) {
    return {
      ...base,
      automation_action: "keep_active_quiet",
      reason:
        "monitor-only quiet skip is a liveness-preserving no-op, not a " +
        "self-stop signal",
      next_trigger:
        "material monitor transition, regression, concrete blocker, or " +
        `${EffectiveAction.AUTONOMOUS_REPLAN_REQUIRED}`,
      spend_policy: "no quota spend for unchanged monitor-only polls",
    };
  }
  if (effectiveAction === EffectiveAction.HEARTBEAT_SETTLED_SKIP) {
    return {
      ...base,
      automation_action: "keep_active_quiet",
      reason:
        "the current heartbeat identity is fully settled; keep the " +
        "automation active so a new turn can select the successor",
      next_trigger: "next heartbeat turn with a fresh turn identity",
      spend_policy: "no quota spend for an already-settled heartbeat turn",
    };
  }
  if (effectiveAction === EffectiveAction.AUTOMATION_PROMPT_UPGRADE_REQUIRED) {
    return {
      ...base,
      automation_action: "repair_automation_prompt_identity",
      reason:
        "the installed automation is stale or unscoped; keep the automation " +
        "active but block delivery until it reruns with a registered agent id",
      spend_policy: "no quota spend for identity prompt upgrade preflight",
    };
  }
  if (effectiveAction === AgentScopeFrontierAction.SUCCESSOR_REPLAN_REQUIRED) {
    const agentScopeFrontier = isRecord(payload.agent_scope_frontier)
      ? payload.agent_scope_frontier
      : {};
    if (pyTruthy(agentScopeFrontier.monitor_blocked_resume_candidates)) {
      return {
        ...base,
        automation_action: "execute_bounded_work",
        reason:
          "a current-agent advancement todo is gated by an open standing " +
          "monitor; repair the gate model before another quiet no-op",
        next_trigger:
          "standing monitor gate repair writeback or fresh quota guard",
        spend_policy:
          "spend once only after validated gate repair/todo writeback",
      };
    }
    return {
      ...base,
      automation_action: "execute_bounded_work",
      reason:
        "a ready deferred successor is visible to this agent; run a bounded " +
        "successor replan or write a no-follow-up rationale before another quiet no-op",
      next_trigger: "deferred successor replan writeback or fresh quota guard",
      spend_policy:
        "spend once only after validated successor replan/todo writeback",
    };
  }
  if (AGENT_SCOPE_FRONTIER_ACTION_SET.has(effectiveAction)) {
    return {
      ...base,
      automation_action: "keep_active_quiet",
      reason:
        "the current agent has no in-scope runnable candidate; this is a " +
        "liveness-preserving no-op until work is reassigned or projected",
      next_trigger:
        "handoff owner progress, reassignment, or a current-agent/unclaimed " +
        "advancement todo",
      spend_policy: "no quota spend for agent-scoped no-candidate checks",
    };
  }
  if (
    mustAttemptWork ||
    recommendedMode === EffectiveAction.AUTONOMOUS_REPLAN_REQUIRED
  ) {
    return {
      ...base,
      automation_action: "execute_bounded_work",
      reason:
        "execution_obligation requires a bounded progress or replan segment " +
        "before another quiet no-op",
      spend_policy: "spend once only after validation and durable writeback",
    };
  }
  if (recommendedMode === "mapped_noop_if_unchanged") {
    return {
      ...base,
      automation_action: "keep_active_noop_if_unchanged",
      reason:
        "unchanged mapped state should stay quiet and active until new evidence " +
        "or a concrete safe handoff appears",
      spend_policy: "no quota spend for unchanged mapped no-op checks",
    };
  }
  return {
    ...base,
    automation_action: "keep_active",
    reason:
      "heartbeat liveness should be preserved unless the repair path is stuck",
    spend_policy:
      "follow heartbeat_recommendation; spend only after validated delivery or " +
      "safe-bypass writeback",
  };
}

export function evaluateAutomationLivenessPolicy(
  params: JsonObject,
): JsonObject {
  if (
    !isRecord(params) ||
    params.schema_version !== AUTOMATION_LIVENESS_REQUEST_SCHEMA
  ) {
    throw new EffectRuntimeRequestError(
      `scheduler.automation_liveness.evaluate requires schema_version=${AUTOMATION_LIVENESS_REQUEST_SCHEMA}`,
    );
  }
  if (!isRecord(params.payload)) {
    throw new EffectRuntimeRequestError(
      "scheduler.automation_liveness.evaluate requires object payload",
    );
  }
  return {
    schema_version: AUTOMATION_LIVENESS_RESULT_SCHEMA,
    liveness: buildAutomationLiveness(params.payload),
  };
}
