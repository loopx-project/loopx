import type {JsonObject} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {jsonObject, requireBoolean, requireJsonObject} from "../runtime_decode.ts";
import {newDelegationReview, onlyPeriodic} from "../work_items/replan_semantics.ts";
import {hostFailureRetryCheck, normalizeHostFailure} from "../turn_driver/host_failure.ts";
import {EffectiveAction} from "./effective_action.generated.ts";
import {boundVisionBaselineAdmission} from "./vision_baseline_admission.ts";

interface RunFacts {
  normal_delivery_allowed: boolean;
  recovery_delivery_allowed: boolean;
  self_repair_allowed: boolean;
  repair_effective_action: string;
  state: string;
  reason: string;
  quota_focus_wait: boolean;
  quota_allowed_slots: bigint | null;
  quota_spent_slots: bigint | null;
  capability_gate: JsonObject | null;
  capability_monitor_fallback: boolean;
  workspace_guard: JsonObject | null;
  automation_prompt_upgrade: JsonObject | null;
  automation_prompt_upgrade_required: boolean;
  periodic_replan_work: JsonObject | null;
  replan_required: boolean;
  replan_applies: boolean;
  replan_execution_pending: boolean;
  replan_settlement_pending: boolean;
  goal_health_ok: boolean;
  inbox_reply_due: boolean;
  inbox_material_review_due?: boolean;
  terminal_no_followup: boolean;
  task_orchestration_contract: JsonObject | null;
  task_orchestration_lane_count: number;
}

interface RunDecision extends JsonObject {
  normal_delivery_allowed: boolean;
  recovery_delivery_allowed: boolean;
  self_repair_allowed: boolean;
  capability_repair_allowed: boolean;
  workspace_repair_allowed: boolean;
  should_run: boolean;
  effective_action: string;
  reason: string;
  state: string;
  quota_patch: JsonObject;
  replan_decision_allowed: boolean;
  goal_route_hint_override: JsonObject | null;
  agent_scope_frontier: JsonObject | null;
  vision_baseline_initialization: boolean;
}

function text(value: unknown, label: string): string {
  if (typeof value !== "string") throw new EffectRuntimeRequestError(`${label} must be a string`);
  return value;
}

function optionalRecord(value: unknown, label: string): JsonObject | null {
  if (value === null || value === undefined) return null;
  const record = requireJsonObject(value, label);
  return Object.keys(record).length ? record : null;
}

function decodeRunFacts(params: JsonObject): RunFacts {
  const taskOrchestrationContract = optionalRecord(params.task_orchestration_contract,
    "task_orchestration_contract");
  return {
    normal_delivery_allowed: requireBoolean(params.normal_delivery_allowed, "normal_delivery_allowed"),
    recovery_delivery_allowed: requireBoolean(params.recovery_delivery_allowed, "recovery_delivery_allowed"),
    self_repair_allowed: requireBoolean(params.self_repair_allowed, "self_repair_allowed"),
    repair_effective_action: text(params.repair_effective_action, "repair_effective_action"),
    state: text(params.state, "state"), reason: text(params.reason, "reason"),
    quota_focus_wait: requireBoolean(params.quota_focus_wait, "quota_focus_wait"),
    quota_allowed_slots: quotaCount(params.quota_allowed_slots, "quota_allowed_slots"),
    quota_spent_slots: quotaCount(params.quota_spent_slots, "quota_spent_slots"),
    capability_gate: optionalRecord(params.capability_gate, "capability_gate"),
    capability_monitor_fallback: requireBoolean(params.capability_monitor_fallback, "capability_monitor_fallback"),
    workspace_guard: optionalRecord(params.workspace_guard, "workspace_guard"),
    automation_prompt_upgrade: optionalRecord(params.automation_prompt_upgrade, "automation_prompt_upgrade"),
    automation_prompt_upgrade_required: requireBoolean(params.automation_prompt_upgrade_required, "automation_prompt_upgrade_required"),
    periodic_replan_work: optionalRecord(params.periodic_replan_work, "periodic_replan_work"),
    replan_required: requireBoolean(params.replan_required, "replan_required"),
    replan_applies: requireBoolean(params.replan_applies, "replan_applies"),
    replan_execution_pending: params.replan_execution_pending === undefined ? false
      : requireBoolean(params.replan_execution_pending, "replan_execution_pending"),
    replan_settlement_pending: params.replan_settlement_pending === undefined ? false
      : requireBoolean(params.replan_settlement_pending, "replan_settlement_pending"),
    goal_health_ok: requireBoolean(params.goal_health_ok, "goal_health_ok"),
    inbox_reply_due: requireBoolean(params.inbox_reply_due, "inbox_reply_due"),
    inbox_material_review_due: params.inbox_material_review_due === undefined
      ? false
      : requireBoolean(params.inbox_material_review_due, "inbox_material_review_due"),
    terminal_no_followup: requireBoolean(params.terminal_no_followup, "terminal_no_followup"),
    task_orchestration_lane_count: nonNegativeCount(params.task_orchestration_lane_count,
      "task_orchestration_lane_count"),
    task_orchestration_contract: taskOrchestrationContract,
  };
}

function nonNegativeCount(value: unknown, label: string): number {
  if (!Number.isSafeInteger(value) || Number(value) < 0)
    throw new EffectRuntimeRequestError(`${label} must be a non-negative safe integer`);
  return Number(value);
}

function quotaCount(value: unknown, label: string): bigint | null {
  if (value === null || value === undefined) return null;
  // Decimal transport preserves Python's integer precision without rounding quota boundaries.
  if (typeof value !== "string" || !/^\d+$/.test(value))
    throw new EffectRuntimeRequestError(`${label} must be a non-negative integer string`);
  return BigInt(value);
}

function guardReason(guard: JsonObject | null, fallback: string): string {
  return (guard ? text(guard.reason ?? "", "guard.reason") : "") || fallback;
}

function clearExecutionLanes(decision: RunDecision): void {
  decision.normal_delivery_allowed = false;
  decision.recovery_delivery_allowed = false;
  decision.self_repair_allowed = false;
  decision.capability_repair_allowed = false;
  decision.workspace_repair_allowed = false;
}

function applyDeliveryGuards(facts: RunFacts, decision: RunDecision): void {
  const gate = facts.capability_gate;
  if (gate && gate.action !== "run" && !facts.capability_monitor_fallback) {
    decision.normal_delivery_allowed = false;
    decision.recovery_delivery_allowed = false;
    decision.capability_repair_allowed = gate.action === "repair_bridge";
    decision.reason = guardReason(gate, decision.capability_repair_allowed
      ? "capability bridge repair required" : "selected todo capability is unavailable");
  }
  if (facts.workspace_guard) {
    clearExecutionLanes(decision);
    decision.workspace_repair_allowed = true;
    decision.reason = guardReason(facts.workspace_guard, "agent workspace guard blocks delivery");
  }
  if (facts.automation_prompt_upgrade_required) {
    clearExecutionLanes(decision);
    decision.reason = guardReason(facts.automation_prompt_upgrade,
      "identity-aware automation prompt upgrade is required");
  }
  decision.should_run = decision.normal_delivery_allowed || decision.recovery_delivery_allowed
    || decision.self_repair_allowed || decision.capability_repair_allowed || decision.workspace_repair_allowed;
}

function quotaEffectiveAction(facts: RunFacts, decision: RunDecision): string {
  if (decision.normal_delivery_allowed) return EffectiveAction.NORMAL_RUN;
  if (decision.recovery_delivery_allowed) return EffectiveAction.OUTCOME_FLOOR_RECOVERY;
  if (decision.workspace_repair_allowed) return EffectiveAction.AGENT_WORKSPACE_REPAIR;
  if (decision.self_repair_allowed) return facts.repair_effective_action || EffectiveAction.CONTROL_PLANE_REPAIR;
  if (decision.capability_repair_allowed) return EffectiveAction.CAPABILITY_BRIDGE_REPAIR;
  if (facts.state === "operator_gate") return EffectiveAction.OPERATOR_GATE_NOTIFY;
  if (facts.state === "blocked_health") return EffectiveAction.BLOCKED_HEALTH;
  if (facts.state === "throttled") return EffectiveAction.THROTTLED_SKIP;
  if (facts.state === "focus_wait" || facts.state === "waiting" || facts.quota_focus_wait)
    return EffectiveAction.BLOCKED_WAIT;
  return EffectiveAction.QUOTA_SKIP;
}

export const QUOTA_EXHAUSTED_MIN_COOLDOWN_SECONDS = 600;
export const QUOTA_EXHAUSTED_MAX_COOLDOWN_SECONDS = 18000;
// A longer initial delay must not multiply the fallback ceiling. An
// explicit provider reset or caller minimum is handled separately.
function waitRecheckSeconds(attempt: number, initialSeconds = 60): number {
  return Math.min(3600, initialSeconds * 2 ** Math.min(attempt - 1, 6));
}

export function isQuotaExhaustedHostFailure(result: JsonObject): boolean {
  const failureKind = jsonObject(result.host_failure)?.kind;
  return result.status === "failed" && result.result_kind === "host_failure"
    && (failureKind === "quota_exhausted"
      || (result.error_code === "quota_exhausted" && failureKind === "unknown"));
}

/** Single authority for quota-exhausted retry cooldown and multi-wave backoff. */
export function quotaCooldownSeconds(result: JsonObject | null | undefined, quotaAttempt = 1): number {
  const explicit = result?.quota_reset_seconds;
  if (typeof explicit === "number" && Number.isSafeInteger(explicit) && explicit > 0) {
    return Math.max(QUOTA_EXHAUSTED_MIN_COOLDOWN_SECONDS, Math.min(QUOTA_EXHAUSTED_MAX_COOLDOWN_SECONDS, explicit));
  }
  const normalizedAttempt = Number.isSafeInteger(quotaAttempt) && quotaAttempt >= 1 ? quotaAttempt : 1;
  return waitRecheckSeconds(normalizedAttempt, QUOTA_EXHAUSTED_MIN_COOLDOWN_SECONDS);
}

/** Duration only. A failed work wake cannot grant admission or retry authority. */
export function quotaCooldownRequest(params: JsonObject): number | null {
  if (!Object.hasOwn(params, "turn"))
    return quotaCooldownSeconds(params, typeof params.quota_attempt === "number" ? params.quota_attempt : 1);
  const turn = jsonObject(params.turn);
  if (turn?.status !== "failed" || turn.result_kind !== "host_failure") return null;
  const failure = normalizeHostFailure(turn.host_failure);
  if (isQuotaExhaustedHostFailure(turn)) return quotaCooldownSeconds(turn, Number(failure.attempt));
  return hostFailureRetryCheck(failure, true)?.outcome === "passed"
    ? Number((failure.retry as JsonObject).backoff_seconds) : null;
}

/** A stopped task can yield to planning or request a fresh check. Neither
 * grants execution. A missing answer can outlast a provider outage. */
export function taskStopWindow(kind: unknown, proof: JsonObject, incomplete: number, waits: number): JsonObject | undefined {
  if (kind === "user_action_required") return {review_if_idle: true};
  if (proof.delivered_live_steer === true) return {recheck: true};
  if (!incomplete && !waits) return;
  // The first verified wait also needs its own nomination when the
  // preferred task cannot run. Scheduled followup still checks cadence.
  if (incomplete === 1 || waits === 1) return {recheck: true};
  const now = proof.observed_at_ms;
  // Only a journal-confirmed absence can keep cooling down after four
  // incomplete replies. Malformed claims still need intervention.
  if (incomplete > 4 && proof.incomplete_result !== "no_typed_host_result") return {};
  if (typeof now !== "number" || !Number.isSafeInteger(now)
      || typeof proof.stop !== "string" || !proof.stop.includes("T")) return {};
  // Only reconsider a bound, stopped attempt. Opening the receiver rechecks
  // the same evidence and an outstanding handoff cannot request another one.
  if (incomplete >= 2 && proof.incomplete_result === "no_typed_host_result" && proof.stalled_thread === true
      && proof.automatic === true && proof.source === "oar" && proof.journal_host === proof.source
      && proof.target === proof.source && Number.isFinite(Date.parse(proof.stop)) && now >= Date.parse(proof.stop))
    return {recheck: true};
  const seconds = incomplete ? waitRecheckSeconds(incomplete - 1, 300) : waitRecheckSeconds(waits);
  const due = Date.parse(proof.stop) + seconds * 1000;
  if (!Number.isSafeInteger(due)) return {};
  if (now >= due) return {recheck: true};
  return {next_eligible_at_ms: due, ...(!incomplete && {review_if_idle: true})};
}

/** Narrow an already admitted Quota decision using a qualified prior attempt.
 * A quiet wait has no rejected basis. Neither branch can grant a new Turn. */
export function replanFollowup(decision: JsonObject, attempt: number | null, rejected: {
  obligation: unknown; deliveredObligation: unknown; context: unknown; deliveredContext: unknown;
  priorDelegation?: unknown; pendingDelegation?: unknown; retryAfterSeconds?: number;
  strideValidationFailed?: boolean;
} | null, minDelaySeconds = 0): JsonObject {
  if (typeof attempt !== "number" || !Number.isSafeInteger(attempt) || attempt < 1
      || decision.should_run !== true || decision.effective_action !== EffectiveAction.AUTONOMOUS_REPLAN_REQUIRED
      || jsonObject(decision.scheduler_hint)?.action !== "run_now") return {};
  if (rejected !== null) {
    const live = jsonObject(decision.autonomous_replan_obligation);
    const packet = jsonObject(decision.replan_action_packet);
    const obligation = packet?.obligation_id, context = jsonObject(live?.replan_context)?.context_id;
    const stride = jsonObject(packet?.stride_control);
    if (typeof obligation !== "string" || !obligation || obligation !== live?.obligation_id
        || obligation !== stride?.reference_obligation_id || obligation !== rejected.obligation
        || obligation !== rejected.deliveredObligation || typeof context !== "string" || !context
        || context !== stride.reference_context_id || typeof rejected.context !== "string" || !rejected.context
        || rejected.context !== rejected.deliveredContext) return {};
    // The periodic review can itself hold every nominally runnable Todo.
    // Its Goal digest excludes receiver-local requests. Compare the same
    // scoped inbox projection from both grants, without minting a new obligation.
    if (context === rejected.context && !newDelegationReview(rejected.priorDelegation, rejected.pendingDelegation)) {
      if (rejected.retryAfterSeconds === undefined) {
        // A stride validation mismatch is the model's malformed review, not
        // stale evidence: honor one bounded self-correction wake carrying the
        // recovery stride_hint before the quiet-wait backoff resumes.
        if (rejected.strideValidationFailed === true && attempt === 1) return {recheck_after_seconds: 0};
        return {};
      }
      minDelaySeconds = rejected.retryAfterSeconds;
    } else if (attempt === 1) {
      // Honor fresh evidence once. Subsequent reviews still back off.
      return {recheck_after_seconds: 0};
    }
  }
  const boundedMin = Number.isInteger(minDelaySeconds) && minDelaySeconds > 0 ? minDelaySeconds : 0;
  return {recheck_after_seconds: Math.max(boundedMin, waitRecheckSeconds(attempt))};
}

// A periodic replan can share a Turn with a chosen Todo. The replan still needs
// a semantic checkpoint. Selection, workspace and lease checks govern execution.
function allowsPeriodicReplanWork(facts: RunFacts, decision: RunDecision): boolean {
  const work = facts.periodic_replan_work;
  const candidate = jsonObject(work?.candidate);
  if (!work || !candidate || decision.effective_action !== EffectiveAction.NORMAL_RUN
      || facts.state !== "eligible" || facts.quota_focus_wait || facts.capability_monitor_fallback
      || facts.task_orchestration_contract || facts.replan_settlement_pending
      || work.monitor_only !== false || work.lane !== "advancement_task"
      || candidate.task_class !== "advancement_task" || candidate.status !== "open"
      || typeof candidate.todo_id !== "string" || !candidate.todo_id.trim()
      || typeof work.replan_obligation_id !== "string" || !work.replan_obligation_id.trim()
      || !onlyPeriodic(work)) return false;
  // The host supplies the scope of its validator, never a routing decision.
  // Whole-result validators cannot independently check a combined response.
  const compatible = work.native_validation_scope == null ||
    (work.native_validation_scope === "selected_todo" && work.completion_validation_required === true);
  if (work.bound === null) {
    return compatible
      && !facts.replan_execution_pending && work.requested === candidate.todo_id
      && work.binding === null && work.phase === null && work.receipt_action === null;
  }
  if (work.bound !== candidate.todo_id || work.phase !== "open"
      || work.receipt_replan_obligation_id !== work.replan_obligation_id) return false;
  const admitted = work.receipt_delivery === true && !facts.replan_execution_pending;
  // Direct Turn launch rechecks a frozen delivery grant without a CLI claim phase.
  if (work.receipt_action === "turn_run_once") {
    return work.binding === null && compatible && admitted;
  }
  // A normal admission awaiting its projected claim must re-enter preparation.
  // Neither a planning-only receipt nor the claim itself grants execution.
  const claimPending = work.receipt_delivery === false && work.lease_required === true
    && typeof work.claim_epoch === "number" && Number.isSafeInteger(work.claim_epoch) && work.claim_epoch > 0;
  return work.binding === "heartbeat_receipt" && work.receipt_action === EffectiveAction.NORMAL_RUN
    && (claimPending || admitted);
}

function applyGoalOverrides(facts: RunFacts, decision: RunDecision): void {
  const inboxPriority = facts.inbox_reply_due;
  const replanSelected = !inboxPriority && facts.replan_required && facts.replan_applies
    && facts.goal_health_ok && !facts.automation_prompt_upgrade_required;
  const quotaExhausted = facts.state === "throttled" || (facts.quota_allowed_slots !== null
    && facts.quota_spent_slots !== null && facts.quota_spent_slots >= facts.quota_allowed_slots);
  const budgetAllowsReplan = !quotaExhausted || facts.replan_execution_pending || facts.replan_settlement_pending;
  const combined = replanSelected && !quotaExhausted && allowsPeriodicReplanWork(facts, decision);
  decision.replan_decision_allowed = replanSelected && budgetAllowsReplan && !combined;
  if (combined) decision.reason = "Periodic review and the selected Todo share one Turn. Follow the writeback contract.";
  if (replanSelected && !budgetAllowsReplan) {
    clearExecutionLanes(decision);
    decision.should_run = false;
    decision.effective_action = EffectiveAction.THROTTLED_SKIP;
    decision.reason = "compute window exhausted; fresh replan has zero extra allowance; "
      + "wait until the window resets or the owner raises the compute budget";
  }
  if (decision.replan_decision_allowed) {
    if (facts.replan_settlement_pending) {
      // A covered frontier can stop new work before its original receipt has
      // settled. Finish that receipt before applying derived terminal stop.
      clearExecutionLanes(decision);
      decision.should_run = true;
      decision.effective_action = EffectiveAction.AUTONOMOUS_REPLAN_REQUIRED;
      decision.reason = "verified replan writeback requires settlement for the original Turn";
      return;
    }
    decision.normal_delivery_allowed = false;
    decision.recovery_delivery_allowed = false;
    decision.workspace_repair_allowed = false;
    decision.should_run = true;
    decision.effective_action = EffectiveAction.AUTONOMOUS_REPLAN_REQUIRED;
    decision.reason = "autonomous replan obligation is selected before monitor quiet "
      + "or agent-scope wait classification";
  }
  if (facts.terminal_no_followup && !inboxPriority) {
    clearExecutionLanes(decision);
    decision.should_run = false;
    decision.state = "terminal_no_followup";
    decision.quota_patch = {state: "terminal_no_followup",
      reason: "derived terminal no-follow-up is confirmed by complete todo sources and an empty frontier"};
    decision.effective_action = EffectiveAction.TERMINAL_NO_FOLLOWUP;
    decision.reason = "Closure evidence and complete Todo sources confirm no remaining work in this scope. "
      + "Stop recurring execution for this scope until explicit resume or newly projected work.";
  }
}

function applyInboxOverrides(facts: RunFacts, decision: RunDecision): void {
  // Preserve the terminal-source exception even when inbox work keeps the lane open.
  if (facts.automation_prompt_upgrade_required && !facts.terminal_no_followup) {
    decision.should_run = false;
    decision.effective_action = EffectiveAction.AUTOMATION_PROMPT_UPGRADE_REQUIRED;
  } else if (facts.inbox_reply_due) {
    clearExecutionLanes(decision);
    decision.should_run = true;
    decision.normal_delivery_allowed = true;
    decision.effective_action = EffectiveAction.LARK_INBOX_REPLY_DUE;
    decision.reason = "a direct Lark question, bot mention, or verified reply to the bot is pending reply";
  }
}

function taskOrchestrationEffectiveAction(facts: RunFacts, decision: RunDecision): [string, string] {
  const contract = facts.task_orchestration_contract;
  if (contract && (text(contract.execution_state ?? "", "execution_state") || "ready") === "ready"
      && decision.should_run && decision.normal_delivery_allowed
      && decision.effective_action === EffectiveAction.NORMAL_RUN) {
    return [EffectiveAction.COORDINATE_TASK_BUNDLE, contract.mode === "adaptive"
      ? "the task coordinator may use admitted child lanes before its own worker-lane delivery"
      : "the explicitly selected task coordinator must activate or resume eligible peer lanes before doing its own worker-lane delivery"];
  }
  return [decision.effective_action, decision.reason];
}

function taskOrchestrationRouteHint(contract: JsonObject | null, laneCount: number): JsonObject | null {
  if (!contract || (text(contract.execution_state ?? "", "execution_state") || "ready") !== "ready") return null;
  return {
    omit_current_agent_next_action: true,
    kind: "task_orchestration",
    route_decision: "coordinate_task_bundle",
    reason: contract.mode === "adaptive"
      ? "task-scoped coordinator may spawn admitted child lanes"
      : "task-scoped coordinator must activate/resume eligible peer lanes",
    peer_lane_count: laneCount,
  };
}

/** Compose base quota admission after source reads; receipt-bound overlays keep their owners. */
export function resolveQuotaRunDecision(params: JsonObject): JsonObject {
  const facts = decodeRunFacts(params);
  const decision: RunDecision = {
    normal_delivery_allowed: facts.normal_delivery_allowed,
    recovery_delivery_allowed: facts.recovery_delivery_allowed,
    self_repair_allowed: facts.self_repair_allowed,
    capability_repair_allowed: false, workspace_repair_allowed: false,
    should_run: false, effective_action: EffectiveAction.QUOTA_SKIP,
    reason: facts.reason, state: facts.state, quota_patch: {}, replan_decision_allowed: false,
    goal_route_hint_override: null,
    agent_scope_frontier: null,
    vision_baseline_initialization: false,
  };
  applyDeliveryGuards(facts, decision);
  decision.effective_action = quotaEffectiveAction(facts, decision);
  applyGoalOverrides(facts, decision);
  applyInboxOverrides(facts, decision);
  [decision.effective_action, decision.reason] = taskOrchestrationEffectiveAction(facts, decision);
  decision.goal_route_hint_override = taskOrchestrationRouteHint(
    facts.task_orchestration_contract, facts.task_orchestration_lane_count);
  return decision;
}

export async function admitQuotaRunDecision(params: JsonObject): Promise<JsonObject> {
  return boundVisionBaselineAdmission(params, resolveQuotaRunDecision(params));
}
