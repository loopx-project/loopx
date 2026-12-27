import {buildAutonomousReplanRecommendation, requiredReplan} from "../goals/goal_frontier/frontier_read_model.ts";
import type {JsonObject} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {requireBoolean, requireJsonObject} from "../runtime_decode.ts";

const HEARTBEAT_READ_ONLY_MAP_ADAPTER_SUFFIX = "_read_only_map_v0";
const HEARTBEAT_POST_HANDOFF_RUN_COMPACT_FIELDS = [
  "generated_at",
  "classification",
  "progress_scope",
  "delivery_batch_scale",
  "delivery_outcome",
  "delivery_turn_kind",
  "health_check",
  "json_exists",
  "markdown_exists",
];

const BASE_RECOMMENDATION: JsonObject = {
  source: "quota.should-run",
  recommended_mode: "skip",
  notify: "DONT_NOTIFY",
  spend_policy:
    "do not append quota spend unless a completed bounded progress segment " +
    "produced substantive progress",
};

const CAPABILITY_GATE_OVERRIDES: Record<string, JsonObject> = {
  repair_bridge: {
    recommended_mode: "repair_capability_bridge",
    notify: "DONT_NOTIFY",
    spend_policy:
      "append exactly one quota spend only after a validated bridge " +
      "repair, todo rewrite, or compact blocker writeback",
  },
  ask_owner: {
    recommended_mode: "ask_owner_for_capability",
    notify: "NOTIFY",
    spend_policy: "do not append quota spend while asking for missing capability",
  },
  skip: {
    recommended_mode: "capability_skip",
    notify: "DONT_NOTIFY",
    spend_policy:
      "do not append quota spend while all executable todos lack " +
      "current capabilities",
  },
};

const GUARD_OVERRIDES: Record<string, JsonObject> = {
  workspace_guard: {
    recommended_mode: "repair_agent_workspace",
    notify: "DONT_NOTIFY",
    spend_policy:
      "do not append quota spend for workspace relocation; rerun quota " +
      "from the independent worktree before delivery",
  },
  automation_prompt_upgrade: {
    recommended_mode: "automation_prompt_upgrade",
    notify: "DONT_NOTIFY",
    spend_policy:
      "do not append quota spend for stale/unscoped automation; " +
      "rerun quota should-run from an identity-scoped prompt",
  },
};

function asObject(value: unknown): JsonObject {
  if (value !== null && typeof value === "object" && !Array.isArray(value)) {
    return {...(value as JsonObject)};
  }
  return {};
}

function optionalObject(value: unknown): JsonObject | null {
  if (value === null || value === undefined) return null;
  if (typeof value === "object" && !Array.isArray(value)) {
    return {...(value as JsonObject)};
  }
  throw new EffectRuntimeRequestError("expected an object or null");
}

function isTruthy(value: unknown): boolean {
  if (value === null || value === undefined || value === false || value === 0 || value === "") {
    return false;
  }
  if (Array.isArray(value)) return value.length > 0;
  if (typeof value === "object") return Object.keys(value).length > 0;
  return true;
}

function nonNegativeInt(value: unknown): number {
  if (!isTruthy(value)) return 0;
  if (typeof value === "boolean") return value ? 1 : 0;
  if (typeof value === "number" && Number.isFinite(value)) return Math.max(0, Math.trunc(value));
  if (typeof value === "string") {
    const parsed = Number(value.trim());
    if (Number.isFinite(parsed)) return Math.max(0, Math.trunc(parsed));
  }
  return 0;
}

function supportsReadOnlyProjectMap(adapterKind: string): boolean {
  const kind = adapterKind.trim();
  return kind === "read_only_project_map_v0" || kind.endsWith(HEARTBEAT_READ_ONLY_MAP_ADAPTER_SUFFIX);
}

function collectTextValues(value: unknown): string[] {
  if (value === null || value === undefined) return [];
  if (typeof value === "string") return [value];
  if (Array.isArray(value)) return value.flatMap(collectTextValues);
  return [String(value)];
}

function hasLifecycleMarker(values: unknown[], marker: string): boolean {
  const target = marker.trim().toLowerCase();
  return values.some((value) =>
    collectTextValues(value).some((text) => text.trim().toLowerCase() === target),
  );
}

function compactLatestRun(run: JsonObject): JsonObject {
  const compacted: JsonObject = {};
  for (const key of HEARTBEAT_POST_HANDOFF_RUN_COMPACT_FIELDS) {
    if (run[key] !== undefined && run[key] !== null) {
      compacted[key] = run[key];
    }
  }
  return compacted;
}

function recommendation(...parts: JsonObject[]): JsonObject {
  const payload: JsonObject = {...BASE_RECOMMENDATION};
  for (const part of parts) {
    Object.assign(payload, part);
  }
  return payload;
}

function followWorkLaneRecommendation(
  labels: JsonObject,
  parts: JsonObject[],
  reason: string,
): JsonObject {
  const recommendedMode =
    typeof labels.recommended_mode === "string" && labels.recommended_mode
      ? labels.recommended_mode
      : "follow_lane_policy";
  const spendPolicy =
    typeof labels.spend_policy === "string" && labels.spend_policy
      ? labels.spend_policy
      : "follow active lane obligation; spend only after validated advancement, concrete blocker writeback, or a material monitor transition";
  return recommendation(...parts, {
    recommended_mode: recommendedMode,
    spend_policy: spendPolicy,
    reason,
  });
}

function applyOverride(refined: JsonObject, override: JsonObject, reasonSource: JsonObject | null): void {
  Object.assign(refined, override);
  const candidate = reasonSource ? reasonSource.reason : null;
  refined.reason = isTruthy(candidate) ? candidate : (isTruthy(refined.reason) ? refined.reason : null);
}

export function buildActionSelectionRecoveryRecommendationPolicy(params: JsonObject): JsonObject {
  const request = requireJsonObject(params, "action selection recovery request");
  if (typeof request.reason !== "string") {
    throw new EffectRuntimeRequestError("reason must be a string");
  }
  return recommendation({
    source: "action_selection_recovery",
    recommended_mode: "quota_skip",
    notify: "DONT_NOTIFY",
    spend_policy: "no quota spend until an eligible Todo is selected",
    reason: request.reason,
    agent_must_attempt: false,
  });
}

// One request uses one set of facts for the base choice and every guard.
// A caller cannot refine an arbitrary recommendation or change should_run midway.
export function buildHeartbeatRecommendationPolicy(request: JsonObject): JsonObject {
  const facts = decodeFacts(request);
  const refined = chooseRecommendation(facts);
  const shouldRun = facts.should_run;
  const capabilityGate = optionalObject(request.capability_gate);
  const capabilityMonitorFallback = optionalObject(request.capability_monitor_fallback);
  const workspaceGuard = optionalObject(request.workspace_guard);
  const automationPromptUpgrade = optionalObject(request.automation_prompt_upgrade);
  const automationPromptUpgradeRequired = requireBoolean(
    request.automation_prompt_upgrade_required,
    "automation_prompt_upgrade_required",
  );
  const blockedPriorityFallback = optionalObject(request.blocked_priority_fallback);

  const capabilityAction =
    isTruthy(capabilityGate) && !isTruthy(capabilityMonitorFallback)
      ? String(capabilityGate!.action ?? "")
      : "";
  const capabilityOverride = Object.hasOwn(CAPABILITY_GATE_OVERRIDES, capabilityAction)
    ? CAPABILITY_GATE_OVERRIDES[capabilityAction] : undefined;
  if (capabilityOverride) {
    applyOverride(refined, capabilityOverride, capabilityGate);
  }

  if (isTruthy(workspaceGuard)) {
    applyOverride(refined, GUARD_OVERRIDES.workspace_guard, workspaceGuard);
  }

  if (automationPromptUpgradeRequired) {
    applyOverride(refined, GUARD_OVERRIDES.automation_prompt_upgrade, automationPromptUpgrade);
  }

  if (isTruthy(blockedPriorityFallback) && shouldRun) {
    refined.blocked_priority_fallback = blockedPriorityFallback;
    if (blockedPriorityFallback!.notify_user === true) {
      refined.notify = "NOTIFY";
      refined.reason = isTruthy(blockedPriorityFallback!.reason)
        ? blockedPriorityFallback!.reason
        : (isTruthy(refined.reason) ? refined.reason : null);
    }
  }

  return refined;
}

interface RecommendationFacts {
  readonly goal_id: string;
  readonly state: string;
  readonly should_run: boolean;
  readonly status: string;
  readonly adapter_kind: string;
  readonly agent_command: unknown;
  readonly lifecycle_phase: unknown;
  readonly lifecycle_flags: unknown;
  readonly quota: JsonObject;
  readonly replan_obligation: JsonObject | null;
  readonly waiting_notify_reason: string;
  readonly has_user_todos: boolean;
  readonly has_agent_todos: boolean;
  readonly lane_state: JsonObject;
  readonly lane_guidance_labels: JsonObject;
  readonly stall_self_repair: JsonObject | null;
  readonly self_repair_enabled: boolean;
  readonly handoff_readiness: JsonObject;
  readonly post_handoff_latest_run: JsonObject;
  readonly post_handoff_primary_outcome: boolean;
  readonly latest_run_progress_scope_raw: string;
  readonly latest_run_progress_scope_compact: string;
}

function decodeFacts(params: JsonObject): RecommendationFacts {
  const request = requireJsonObject(params, "heartbeat recommendation build request");
  const reqStr = (field: string): string => {
    const val = request[field];
    if (typeof val !== "string") throw new EffectRuntimeRequestError(`${field} must be a string`);
    return val;
  };
  return {
    goal_id: reqStr("goal_id"),
    state: reqStr("state"),
    should_run: requireBoolean(request.should_run, "should_run"),
    status: reqStr("status"),
    adapter_kind: reqStr("adapter_kind"),
    agent_command: request.agent_command ?? null,
    lifecycle_phase: request.lifecycle_phase ?? null,
    lifecycle_flags: request.lifecycle_flags ?? null,
    quota: asObject(request.quota),
    replan_obligation: optionalObject(request.replan_obligation),
    waiting_notify_reason: typeof request.waiting_notify_reason === "string" ? request.waiting_notify_reason : "",
    has_user_todos: requireBoolean(request.has_user_todos, "has_user_todos"),
    has_agent_todos: requireBoolean(request.has_agent_todos, "has_agent_todos"),
    lane_state: asObject(request.lane_state),
    lane_guidance_labels: asObject(request.lane_guidance_labels),
    stall_self_repair: optionalObject(request.stall_self_repair),
    self_repair_enabled: requireBoolean(request.self_repair_enabled, "self_repair_enabled"),
    handoff_readiness: asObject(request.handoff_readiness),
    post_handoff_latest_run: asObject(request.post_handoff_latest_run),
    post_handoff_primary_outcome: requireBoolean(
      request.post_handoff_primary_outcome,
      "post_handoff_primary_outcome",
    ),
    latest_run_progress_scope_raw:
      typeof request.latest_run_progress_scope_raw === "string"
        ? request.latest_run_progress_scope_raw
        : "",
    latest_run_progress_scope_compact:
      typeof request.latest_run_progress_scope_compact === "string"
        ? request.latest_run_progress_scope_compact
        : "",
  };
}

function controlPlanePostHandoffObservationHint(facts: RecommendationFacts): JsonObject | null {
  if (!facts.self_repair_enabled) return null;
  if (facts.adapter_kind !== "harness_self_improvement") return null;
  if (isTruthy(facts.agent_command)) return null;
  if (facts.handoff_readiness.post_handoff_run_seen !== true) return null;
  if (String(facts.handoff_readiness.handoff_status ?? "") !== "post_handoff_run_seen") return null;
  if (!facts.post_handoff_primary_outcome) return null;
  return {
    source: "quota.should-run",
    recommended_mode: "post_handoff_observe_if_unchanged",
    stop_if_unchanged: true,
    notify: "DONT_NOTIFY",
    reason:
      "control-plane self-repair is enabled and the latest post-handoff " +
      "implementation run already reached the primary outcome; inspect " +
      "registry/status/run history/repo state, then stay quiet if no new " +
      "evidence or concrete safe work is found",
    spend_policy:
      "do not append quota spend for an unchanged post-handoff observation; " +
      "spend only after a new validated artifact, repair, or durable state " +
      "writeback advances the control-plane contract",
    latest_run: compactLatestRun(facts.post_handoff_latest_run),
  };
}

function chooseRecommendation(facts: RecommendationFacts): JsonObject {

  // 1. Stall self-repair
  const repair = facts.stall_self_repair;
  if (
    repair &&
    isTruthy(repair.allowed) &&
    !(facts.state === "operator_gate" && repair.trigger !== "user_gate_scope_projection_drift")
  ) {
    return recommendation({
      recommended_mode: isTruthy(repair.recommended_mode)
        ? repair.recommended_mode
        : "repair_control_plane_stall",
      notify: isTruthy(repair.notify) ? repair.notify : "DONT_NOTIFY",
      spend_policy: isTruthy(repair.spend_policy)
        ? repair.spend_policy
        : BASE_RECOMMENDATION.spend_policy,
      reason: isTruthy(repair.reason)
        ? repair.reason
        : "control-plane stall requires bounded repair",
      repair_focus: repair.repair_focus ?? null,
    });
  }

  // 2. Operator gate
  if (facts.state === "operator_gate") {
    return recommendation({
      recommended_mode: "ask_operator_gate",
      notify: "NOTIFY",
      spend_policy: "do not append quota spend while asking the operator gate",
      reason: "operator gate blocks the gated delivery path",
    });
  }

  // 3. Autonomous replan obligation
  if (facts.should_run && requiredReplan(facts.replan_obligation)) {
    return recommendation(buildAutonomousReplanRecommendation(facts.replan_obligation));
  }

  // 4. Waiting user todo
  if ((facts.state === "focus_wait" || facts.state === "waiting") && facts.has_user_todos) {
    return recommendation({
      recommended_mode: "blocker_push_notify",
      notify: "NOTIFY",
      repeat_notification_required: true,
      spend_policy: "do not append quota spend for the blocker-push turn",
      reason: facts.waiting_notify_reason,
    });
  }

  // 5. Outcome floor
  if (facts.state === "focus_wait" && isTruthy(facts.quota.handoff_outcome_floor_block)) {
    if (isTruthy(facts.quota.outcome_floor_blocker_projected)) {
      return recommendation({
        recommended_mode: "outcome_floor_blocker_projected_noop",
        notify: "DONT_NOTIFY",
        spend_policy:
          "do not append quota spend while the same concrete outcome-floor " +
          "blocker is already projected and no executable agent todo exists",
        reason: String(
          isTruthy(facts.quota.reason)
            ? facts.quota.reason
            : "outcome-floor blocker is already projected; wait for fresh outcome evidence",
        ),
      });
    }
    const reason = String(
      isTruthy(facts.quota.reason) ? facts.quota.reason : "handoff outcome floor is not met",
    );
    if (isTruthy(facts.quota.safe_bypass_allowed)) {
      return recommendation({
        recommended_mode: "outcome_floor_recovery",
        notify: "DONT_NOTIFY",
        spend_policy:
          "append exactly one quota spend only after a validated " +
          "ranker/cross-domain evidence artifact or concrete blocker writeback; " +
          "do not spend for another surface-only report",
        reason,
      });
    }
    return recommendation({
      recommended_mode: "report_handoff_outcome_blocker",
      notify: "NOTIFY",
      spend_policy:
        "do not append quota spend while reporting the handoff " +
        "outcome-floor blocker",
      reason,
    });
  }

  // 6. Quota skip
  if (!facts.should_run) {
    return recommendation({
      recommended_mode: "quota_skip",
      reason: `quota state is ${facts.state}; skip delivery compute`,
    });
  }

  // 7. Approved project-agent command
  if (isTruthy(facts.agent_command)) {
    return recommendation({
      recommended_mode: "run_agent_command",
      command: String(facts.agent_command),
      notify: "DONT_NOTIFY",
      spend_policy:
        "append exactly one heartbeat spend after the command completes " +
        "and validation/writeback are saved",
      reason: "current status exposes an approved project-agent command",
    });
  }

  // 8. Monitor lane
  const lane = facts.lane_state;
  if (lane.lane === "continuous_monitor") {
    const mustAttempt = lane.must_attempt_work;
    if (mustAttempt === false) {
      if (facts.has_user_todos) {
        return recommendation({
          recommended_mode: "monitor_quiet_until_material_transition",
          spend_policy:
            "do not append quota spend or repeat a blocker notification " +
            "for a monitor-only poll; keep the open user todo visible in " +
            "the payload and wait for a material monitor transition",
          reason:
            "monitor-only polling has no material transition to write " +
            "back; the current open user todo is already part of the " +
            "durable active state",
        });
      }
      const nonRunnableCount = nonNegativeInt(lane.non_runnable_non_monitor_count);
      const reason = nonRunnableCount
        ? "no executable advancement todo is runnable; " +
          `${nonRunnableCount} non-monitor todo(s) are ` +
          "blocked or otherwise non-executable, and the remaining " +
          "schedulable work is non-due monitor-class"
        : "all visible open agent todos are monitor-class work with no " +
          "material transition to record";
      return recommendation({
        recommended_mode: "monitor_quiet_until_material_transition",
        spend_policy:
          "do not append quota spend until a material monitor transition, " +
          "regression, or concrete blocker is validated and written back",
        reason,
      });
    }
    if (mustAttempt === true && !facts.has_user_todos) {
      const monitorReason =
        typeof facts.lane_guidance_labels.monitor_reason === "string" &&
        facts.lane_guidance_labels.monitor_reason
          ? facts.lane_guidance_labels.monitor_reason
          : "active lane policy governs monitor-vs-advancement routing";
      const payload = followWorkLaneRecommendation(
        facts.lane_guidance_labels,
        [],
        monitorReason,
      );
      if (Object.keys(facts.post_handoff_latest_run).length > 0) {
        const latestRun = compactLatestRun(facts.post_handoff_latest_run);
        latestRun.progress_scope = facts.latest_run_progress_scope_raw;
        payload.latest_run = latestRun;
      }
      return payload;
    }
  }

  // 9. First read-only map
  if (facts.status === "connected_without_run" && supportsReadOnlyProjectMap(facts.adapter_kind)) {
    return recommendation({
      recommended_mode: "run_first_read_only_map",
      command: `loopx read-only-map --goal-id ${facts.goal_id}`,
      notify: "NOTIFY",
      spend_policy:
        "append exactly one heartbeat spend after the read-only map " +
        "run is saved and validated",
      reason: "connected read-only project has no saved compact run yet",
    });
  }

  // 10. Mapped noop
  const mapped =
    facts.status === "read_only_project_map" ||
    hasLifecycleMarker([facts.lifecycle_phase, facts.lifecycle_flags], "mapped");
  if (mapped && !facts.has_user_todos && !facts.has_agent_todos && !isTruthy(facts.agent_command)) {
    return recommendation({
      recommended_mode: "mapped_noop_if_unchanged",
      stop_if_unchanged: true,
      spend_policy:
        "do not run another dry-run or append quota spend when the latest " +
        "read-only map is still current and there is no new user instruction, " +
        "owner evidence, agent todo, stale source, or safe handoff",
      reason:
        "latest compact read-only map already exists; wait for new " +
        "evidence or a concrete safe action",
    });
  }

  // 11. Post-handoff observation
  const postHandoff = controlPlanePostHandoffObservationHint(facts);
  if (postHandoff && !facts.has_user_todos) {
    const latestRun = asObject(postHandoff.latest_run);
    const progressScope = facts.latest_run_progress_scope_compact;
    if (Object.keys(latestRun).length > 0) {
      if (!Object.hasOwn(latestRun, "progress_scope")) {
        latestRun.progress_scope = progressScope;
      }
      postHandoff.latest_run = latestRun;
    }
    const activeObservation: JsonObject = {};
    for (const [key, value] of Object.entries(postHandoff)) {
      if (key !== "stop_if_unchanged") activeObservation[key] = value;
    }
    if (facts.has_agent_todos && progressScope === "dependency_observation") {
      return followWorkLaneRecommendation(
        facts.lane_guidance_labels,
        [activeObservation],
        "latest post-handoff run was dependency observation; the work " +
          "lane contract decides whether to advance backlog or record a " +
          "material transition",
      );
    }
    if (facts.has_agent_todos) {
      return recommendation(activeObservation, {
        recommended_mode: "post_handoff_observe_then_backlog_step",
        spend_policy:
          "observe registry/status/run history/repo state first; if unchanged, " +
          "advance scope-bounded agent-todo work and append " +
          "quota spend only after validation and durable writeback",
        reason:
          "latest post-handoff implementation reached the primary outcome, " +
          "but an open agent todo remains; observe for new blockers first, " +
          "then advance scope-bounded backlog work instead of quiet idling",
      });
    }
    return recommendation(postHandoff);
  }

  // 12. Default steering audit
  return recommendation({
    recommended_mode: "steering_audit_then_one_step",
    spend_policy:
      "append exactly one heartbeat spend only after scope-bounded work " +
      "is validated and written back; one_step: mode, not an operation limit",
    reason:
      "eligible Codex-ready goal requires the standard steering audit " +
      "before delivery",
  });
}
