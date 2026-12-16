/**
 * TypeScript single-authority owner for goal_frontier read-model projection
 * and vision-audit payload builders.
 */
import {compactPythonWhitespace} from "../../coordination/todo_agents.ts";
import type {JsonObject} from "../../runtime_decode.ts";
import {EffectRuntimeRequestError} from "../../effect_runtime_errors.ts";

type JsonValue = unknown;

const GOAL_FRONTIER_PROJECTION_SCHEMA_VERSION = "goal_frontier_projection_v0";
const VISION_CONTINUATION_AUDIT_SCHEMA_VERSION = "vision_continuation_audit_v0";
const VISION_GAP_JUDGE_SCHEMA_VERSION = "vision_gap_judge_v0";
const AUTONOMOUS_REPLAN_DECISION_SCHEMA_VERSION = "autonomous_replan_decision_v0";
const AUTONOMOUS_REPLAN_REQUIRED_MODE = "autonomous_replan_required";

function isRecord(value: unknown): value is JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function pyTruthy(value: unknown): boolean {
  if (value === null || value === undefined || value === false || value === 0 || value === "") {
    return false;
  }
  if (Array.isArray(value)) return value.length > 0;
  if (typeof value === "object") return Object.keys(value as JsonObject).length > 0;
  return true;
}

function compactProjectionText(value: unknown, limit = 360): string | null {
  if (!pyTruthy(value)) return null;
  const text = compactPythonWhitespace(String(value));
  if (!text) return null;
  const chars = Array.from(text);
  return chars.length <= limit ? text : chars.slice(0, limit).join("");
}

function safeNonNegativeInt(value: unknown): number {
  if (!pyTruthy(value)) return 0;
  if (typeof value === "number" && Number.isFinite(value)) {
    return Math.max(0, Math.trunc(value));
  }
  if (typeof value === "string") {
    const trimmed = value.trim();
    if (/^[+-]?\d+$/.test(trimmed)) {
      const parsed = Number.parseInt(trimmed, 10);
      return Number.isFinite(parsed) ? Math.max(0, parsed) : 0;
    }
  }
  return 0;
}

function recordList(value: unknown): JsonObject[] {
  if (!Array.isArray(value)) return [];
  return value.filter((entry): entry is JsonObject => isRecord(entry));
}

export function buildVisionGapJudge(params: {
  goalId?: string | null;
  agentId?: string | null;
  acceptanceGaps?: unknown;
}): JsonObject {
  const gaps = recordList(params.acceptanceGaps);
  const firstGap = gaps[0] ?? {};
  const reason = compactProjectionText(
    pyTruthy(firstGap.replan_trigger_summary)
      ? firstGap.replan_trigger_summary
      : "active per-agent vision still has an open acceptance gap",
    220,
  );
  return {
    schema_version: VISION_GAP_JUDGE_SCHEMA_VERSION,
    goal_id: params.goalId ?? null,
    agent_id: params.agentId ?? null,
    done: false,
    decision: "continue",
    reason: reason ?? "active per-agent vision still has an open acceptance gap",
    agent_judge_instruction:
      "Judge vision closure: compare active vision acceptance_summary " +
      "with the host-projected agent-scoped coverage ledger. " +
      "Inspect permitted registry-declared material references before bounded " +
      "public web research. " +
      "Mark done only when evidence proves completion, a blocker/user " +
      "gate, or superseding/no-follow-up closure; otherwise continue.",
    evidence_read_instruction:
      "Use the host-projected compact coverage ledger and uncovered frontier. " +
      "The agent-scoped evidence log remains the durable source and an optional " +
      "diagnostic readback, not a model-executed closure gate.",
    registry_read_instruction:
      "Before external research, inspect the selected goal's registry-declared " +
      "topic_authority and project_materials metadata, preferring any projected " +
      "replan_context or agent_material_frontier. Use role, freshness, revision, " +
      "boundary, gate_status, and conflict_rule to choose permitted references. " +
      "Registration guides discovery; it neither grants access nor proves acceptance.",
    external_research_instruction:
      "If projected evidence, the evidence log, and permitted registry-declared " +
      "references remain missing, stale, or too weak and the acceptance question " +
      "depends on public facts, run bounded public web research using primary or " +
      "authoritative sources; record confirmed/refuted findings as public-safe " +
      "evidence or a compact vision replan trigger before judging.",
    research_writeback_required_when_used: [
      "source_url_or_public_reference",
      "confirmed_or_refuted_finding",
      "supports_or_refutes_acceptance_gap",
      "successor_todo_or_vision_replan_trigger",
    ],
    done_only_when: [
      "authoritative_evidence_satisfies_acceptance",
      "final_deliverable_or_eval_output_satisfies_acceptance",
      "blocker_or_user_gate_is_projected",
      "superseding_vision_or_no_followup_closes_the_frontier",
    ],
    continue_when: [
      "evidence_is_missing_weak_or_stale",
      "todo_lifecycle_or_protocol_status_is_the_only_proof",
      "acceptance_gap_is_still_projected",
    ],
    otherwise: "continue",
  };
}

export function buildVisionContinuationAudit(params: {
  goalId?: string | null;
  agentId?: string | null;
  acceptanceGaps?: unknown;
}): JsonObject | null {
  const compactGaps = recordList(params.acceptanceGaps);
  if (compactGaps.length === 0) return null;
  const acceptanceRequirements: string[] = [];
  const triggerKindsSeen = new Set<string>();
  const triggerKinds: string[] = [];
  for (const gap of compactGaps) {
    const req = compactProjectionText(gap.acceptance_summary, 180);
    if (req !== null) acceptanceRequirements.push(req);
    const kind = compactProjectionText(gap.kind, 80);
    if (kind !== null && !triggerKindsSeen.has(kind)) {
      triggerKindsSeen.add(kind);
      triggerKinds.push(kind);
    }
  }
  const audit: JsonObject = {
    schema_version: VISION_CONTINUATION_AUDIT_SCHEMA_VERSION,
    required: true,
    agent_id: params.agentId ?? null,
    decision: "acceptance_gap_open",
    selected_todo_is_goal_completion: false,
    closeout_allowed_without_evidence: false,
    trigger_count: compactGaps.length,
    trigger_kinds: triggerKinds.slice(0, 5),
    acceptance_gaps: compactGaps.slice(0, 5),
    vision_gap_judge: buildVisionGapJudge({
      goalId: params.goalId,
      agentId: params.agentId,
      acceptanceGaps: compactGaps,
    }),
    authoritative_evidence_kinds: [
      "changed_files",
      "public_safe_evidence_records",
      "public_web_research_findings",
      "evaluation_outputs",
      "successor_state",
      "blocker_state",
      "superseding_agent_vision",
    ],
    not_satisfied_by: [
      "todo_completion_alone",
      "autonomous_replan_ack_alone",
      "vision_checkpoint_alone",
      "registry_registration_alone",
      "no_followup_without_acceptance_evidence",
    ],
    required_before_closeout: [
      "derive_requirements_from_active_vision_and_current_todo",
      "name_authoritative_evidence_for_each_requirement",
      "inspect_registry_declared_materials_before_external_research",
      "run_bounded_public_research_when_local_evidence_is_missing",
      "create_successor_or_write_vision_replan_trigger_when_unproven",
    ],
    recommended_action:
      "audit active per-agent vision acceptance before todo closeout; " +
      "if evidence is weak or missing, inspect registry-declared material " +
      "references before bounded public research, then keep the vision " +
      "active with a successor todo or --vision-replan-trigger",
  };
  if (acceptanceRequirements.length > 0) {
    audit.acceptance_requirements = acceptanceRequirements.slice(0, 5);
  }
  const diagnostics: JsonObject[] = [];
  for (const gap of compactGaps) {
    if (pyTruthy(gap.reason_code) && pyTruthy(gap.component_checks) && pyTruthy(gap.resolution_hint)) {
      diagnostics.push({
        reason_code: gap.reason_code!,
        component_checks: gap.component_checks!,
        resolution_hint: gap.resolution_hint!,
      });
    }
  }
  if (diagnostics.length > 0) {
    audit.outcome_checkpoint_diagnostics = diagnostics.slice(0, 5);
  }
  return audit;
}

export function compactReplanObligation(replanObligation: JsonObject): JsonObject {
  const compact: JsonObject = {
    schema_version: replanObligation.schema_version ?? null,
    obligation_id: replanObligation.obligation_id ?? null,
    stall_threshold: replanObligation.stall_threshold ?? null,
    trigger_count: replanObligation.trigger_count ?? null,
    triggers: pyTruthy(replanObligation.triggers) ? replanObligation.triggers! : [],
    stop_condition: replanObligation.stop_condition ?? null,
  };
  if (pyTruthy(replanObligation.frontier_identity)) {
    compact.frontier_identity = replanObligation.frontier_identity!;
  }
  if (isRecord(replanObligation.replan_novelty_policy)) {
    compact.replan_novelty_policy = {
      evidence_source: "compact_run_history",
      delivery: "host_projected",
      writeback: "typed_semantic_delta",
    };
  }
  if (isRecord(replanObligation.replan_ack_feedback)) {
    compact.replan_ack_feedback = replanObligation.replan_ack_feedback;
    compact.recommended_action = replanObligation.recommended_action ?? null;
  }
  return compact;
}

export function buildAutonomousReplanRecommendation(
  replanObligation: JsonObject,
  reason?: string | null,
): JsonObject {
  return {
    recommended_mode: AUTONOMOUS_REPLAN_REQUIRED_MODE,
    notify: "NOTIFY",
    replan_obligation: compactReplanObligation(replanObligation),
    spend_policy:
      "append exactly one heartbeat spend only after executing the selected " +
      "replan slice, validating it, and writing back todo split/add/retire state",
    reason:
      (reason && reason.length > 0 ? reason : null) ??
      "status exposes an autonomous replan obligation; advance the goal-level " +
        "planning-trigger slice before monitor-only or agent-scope wait " +
        "classification; replan turns always notify because DONT_NOTIFY would " +
        "mislead agents into a quiet no-op",
  };
}

export function buildAutonomousReplanDecision(replanObligation: JsonObject): JsonObject {
  const triggers = Array.isArray(replanObligation.triggers) ? replanObligation.triggers : [];
  const kinds: JsonValue[] = [];
  for (const trigger of triggers) {
    if (isRecord(trigger) && pyTruthy(trigger.kind)) {
      kinds.push(trigger.kind!);
    }
  }
  return {
    schema_version: AUTONOMOUS_REPLAN_DECISION_SCHEMA_VERSION,
    required: true,
    decision: AUTONOMOUS_REPLAN_REQUIRED_MODE,
    decision_plane: "goal_frontier_before_lane_quiet_or_agent_scope_wait",
    not_disturbed_by: ["monitor_quiet_skip", "agent_scope_wait", "agent_scope_exhausted"],
    trigger_count: safeNonNegativeInt(replanObligation.trigger_count),
    triggers: kinds,
  };
}

export function buildGoalFrontierProjection(params: JsonObject): JsonObject {
  const goalId = String(params.goal_id ?? "");
  const agentId = typeof params.agent_id === "string" ? params.agent_id : null;
  const userCounts = isRecord(params.user_counts) ? params.user_counts : {};
  const agentCounts = isRecord(params.agent_counts) ? params.agent_counts : {};
  const currentClaimed = typeof params.current_agent_claimed_advancement_count === "number"
    ? params.current_agent_claimed_advancement_count
    : 0;
  const unclaimed = typeof params.unclaimed_advancement_count === "number"
    ? params.unclaimed_advancement_count
    : 0;
  const otherClaimed = typeof params.other_agent_claimed_advancement_count === "number"
    ? params.other_agent_claimed_advancement_count
    : 0;
  const monitorOnlyLane = params.monitor_only_lane === true;
  const replanObligation = isRecord(params.replan_obligation) ? params.replan_obligation : null;
  const replanRequired = replanObligation !== null && pyTruthy(replanObligation.required);

  const blockers: string[] = [];
  if (monitorOnlyLane) blockers.push("monitor_only_lane");
  if (currentClaimed === 0 && unclaimed === 0 && otherClaimed > 0) {
    blockers.push("other_agent_claimed_advancement");
  }
  if (replanRequired) blockers.push("autonomous_replan_obligation");
  const visionWaitState = isRecord(params.vision_wait_state) ? params.vision_wait_state : null;
  if (visionWaitState !== null) {
    blockers.push(
      visionWaitState.reason_code === "current_agent_blocker"
        ? "current_agent_blocker"
        : "vision_blocked_successor_wait",
    );
  }

  const compactAcceptanceGaps = recordList(params.acceptance_gaps);
  const visionContinuationAudit = buildVisionContinuationAudit({
    goalId,
    agentId,
    acceptanceGaps: compactAcceptanceGaps,
  });

  const projection: JsonObject = {
    schema_version: GOAL_FRONTIER_PROJECTION_SCHEMA_VERSION,
    goal_id: goalId,
    agent_id: agentId,
    source: "quota_should_run",
    normalized_progress: {
      user_open_count: userCounts.open ?? 0,
      agent_open_count: agentCounts.open ?? 0,
      agent_advancement_open_count: agentCounts.advancement ?? 0,
      agent_monitor_open_count: agentCounts.monitor ?? 0,
      agent_monitor_due_count: agentCounts.monitor_due ?? 0,
      agent_watch_only_monitor_due_count: agentCounts.watch_only_monitor_due ?? 0,
    },
    remaining_advancement_frontier: {
      current_agent_claimed_advancement_count: currentClaimed,
      unclaimed_advancement_count: unclaimed,
      other_agent_claimed_advancement_count: otherClaimed,
    },
    monitor_only_lanes: {
      present: monitorOnlyLane,
      quiet_until_material_transition: monitorOnlyLane,
    },
    deferred_successors: isRecord(params.deferred_successors)
      ? params.deferred_successors
      : {
          ready_count: 0,
          blocked_count: 0,
          current_agent_ready_count: 0,
          ready_todo_ids: [],
        },
    acceptance_gaps: compactAcceptanceGaps.slice(0, 5),
    autonomy_blockers: blockers,
    replan_required: replanRequired,
  };
  if (visionContinuationAudit !== null) {
    projection.vision_continuation_audit = visionContinuationAudit;
  }
  if (Array.isArray(params.fallback_gaps) && params.fallback_gaps.length > 0) {
    projection.fallback_gaps = params.fallback_gaps.slice(0, 1);
  }
  if (visionWaitState !== null) {
    projection.vision_wait_state = visionWaitState;
  }
  if (replanRequired && replanObligation !== null) {
    projection.autonomous_replan_decision = buildAutonomousReplanDecision(replanObligation);
  }
  if (isRecord(params.todo_backlog_hygiene)) {
    const triageHint = params.todo_backlog_hygiene.replan_triage_hint;
    if (isRecord(triageHint) && triageHint.triage_recommended === true) {
      projection.backlog_hygiene_triage = {...triageHint};
    }
  }
  return projection;
}

export function dispatchGoalFrontierProjectionPolicy(params: JsonObject): unknown {
  const op = typeof params.op === "string" ? params.op : "";
  switch (op) {
    case "vision_gap_judge":
      return buildVisionGapJudge({
        goalId: typeof params.goal_id === "string" ? params.goal_id : null,
        agentId: typeof params.agent_id === "string" ? params.agent_id : null,
        acceptanceGaps: params.acceptance_gaps,
      });
    case "vision_continuation_audit":
      return buildVisionContinuationAudit({
        goalId: typeof params.goal_id === "string" ? params.goal_id : null,
        agentId: typeof params.agent_id === "string" ? params.agent_id : null,
        acceptanceGaps: params.acceptance_gaps,
      });
    case "compact_replan_obligation":
      return compactReplanObligation(
        isRecord(params.replan_obligation) ? params.replan_obligation : {},
      );
    case "autonomous_replan_recommendation":
      return buildAutonomousReplanRecommendation(
        isRecord(params.replan_obligation) ? params.replan_obligation : {},
        typeof params.reason === "string" ? params.reason : null,
      );
    case "autonomous_replan_decision":
      return buildAutonomousReplanDecision(
        isRecord(params.replan_obligation) ? params.replan_obligation : {},
      );
    case "goal_frontier_projection":
      return buildGoalFrontierProjection(params);
    default:
      throw new EffectRuntimeRequestError(
        `unsupported goal.frontier_projection.project op: ${op}`,
      );
  }
}
