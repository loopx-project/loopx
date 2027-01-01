import {completeGoalNarrative} from "./goal_context_source.ts";
import {actionSelectionNeedsRecovery} from "./action_selection_admission.ts";
import {hasGoalAcceptanceBasis} from "../goals/acceptance_contract.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import {projectTurnStartUnavailableContext} from "../capability_hooks.ts";
import { createHash } from "node:crypto";
import {
  requireBoolean,
  requireJsonObject,
  requireNonEmptyString,
  requireStringArray,
  requireStringLiteral,
  optionalNonEmptyString,
  jsonObject,
} from "../runtime_decode.ts";
import { parseTodoTimestampMicros } from "../runtime_timestamp.ts";
import { EffectiveAction } from "../quota/effective_action.generated.ts";
import { ENVELOPED_SHA256_PATTERN } from "../content_digest.ts";

import type { JsonObject } from "../effect_program.ts";
import { AGENT_SCOPE_FRONTIER_ACTIONS, AgentScopeFrontierAction } from "../agents/agent_scope_frontier.generated.ts";
import { pendingAutomaticResumeCondition } from "../todos/automatic_resume.ts";
import {compactTodoContextSource} from "../quota/context_delivery.ts";
import {compactPythonWhitespace} from "../coordination/python_whitespace.ts";

function exactBlockedSuccessorWait(request: JsonObject, monitorWait = false): JsonObject | null {
  const wait = jsonObject(request.vision_wait_state);
  const exact = (request.effective_action === AgentScopeFrontierAction.AGENT_SCOPE_WAIT ||
    monitorWait && request.effective_action === EffectiveAction.MONITOR_QUIET_SKIP) &&
    wait?.schema_version === "goal_vision_wait_state_v0" && wait.state === "waiting" &&
    wait.reason_code === "exact_blocked_successor" && wait.automatic_resume === true &&
    typeof wait.selected_todo_id === "string" && !!wait.selected_todo_id &&
    typeof wait.resume_when === "string" && !!wait.resume_when;
  return exact && wait ? wait : null;
}

/** Share the resume owner's source proof; a Turn binding retains supervision. */
function pendingAutomaticSuccessor(request: JsonObject, wait: JsonObject | null): JsonObject | null {
  const receipt = jsonObject(request.heartbeat_receipt);
  const unbound = request.heartbeat_receipt == null || (!!receipt &&
    ["committed", "replayed"].includes(String(receipt.status)) &&
    !("settlement_identity" in receipt) && !("pending_action_selection" in receipt));
  if (!unbound || typeof request.agent_id !== "string" || !request.agent_id) return null;
  if (!wait) {
    const scoped = jsonObject(request.scope_wait_todo);
    return scoped ? pendingAutomaticResumeCondition(scoped, request.agent_id) : null;
  }
  const count = wait.waiting_todo_count;
  const complete = typeof count === "number" && Number.isSafeInteger(count) && count > 0 &&
    (wait.pending_resume_count === undefined ? count === 1 : wait.pending_resume_count === count);
  if (!complete || wait.agent_id !== request.agent_id) return null;
  return pendingAutomaticResumeCondition({todo_id: wait.selected_todo_id,
    status: wait.selected_todo_status, claimed_by: wait.selected_todo_claimed_by,
    resume_when: wait.resume_when, resume_monitor_generation: wait.resume_monitor_generation,
    resume_condition: wait.resume_condition}, request.agent_id);
}

/** A proven pending automatic successor needs only fresh source rechecks.
 * This read model never relaxes an existing Turn binding or settlement fence.
 * Unknown dependencies retain their bounded observation/replan policy. */
export function projectBlockedSuccessorWaitObservation(request: JsonObject): JsonObject {
  if (request.effective_action === EffectiveAction.MONITOR_QUIET_SKIP) {
    // The automatic heartbeat must distinguish a proven future clock from a
    // quiet Monitor result that still counts towards the blocked-wait limit.
    return {required: projectSchedulerArbitration(request).scheduled_recheck_after_seconds === undefined};
  }
  const wait = exactBlockedSuccessorWait(request);
  const receipt = jsonObject(request.heartbeat_receipt);
  // The unbound receipt records this Turn's single observation. Monitor
  // history retains the frontier identity for cross-Turn evidence.
  const observed = receipt?.schema_version === "heartbeat_quota_receipt_v0" &&
    typeof receipt.event_id === "string" && Boolean(receipt.event_id) &&
    ["committed", "replayed"].includes(String(receipt.status)) &&
    !("settlement_identity" in receipt) && !("pending_action_selection" in receipt) &&
    ["appended", "replayed"].includes(String(receipt.stall_observation));
  return {required: !!wait && !observed && pendingAutomaticSuccessor(request, wait) === null};
}

export const INTERACTION_CONTRACT_SCHEMA_VERSION =
  "loopx_interaction_contract_v0";
export const INTERACTION_EXECUTION_FACTS_SCHEMA_VERSION =
  "interaction_execution_facts_v0";
export const INTERACTION_EXECUTION_DECISION_SCHEMA_VERSION =
  "interaction_execution_decision_v0";

export const USER_CHANNEL_NOTIFICATION_POLICIES = ["NOTIFY", "DONT_NOTIFY"] as const;

// Interaction mode names the obligation; derive its existing compatibility
// spelling from the owner-generated effective-action value.
const EXTERNAL_OBSERVATION_MODE =
  EffectiveAction.EXTERNAL_EVIDENCE_OBSERVE.replace("observe", "observation");

export interface UserInteractionChannel extends JsonObject {
  action_required: boolean;
  notify: (typeof USER_CHANNEL_NOTIFICATION_POLICIES)[number];
  non_blocking?: true;
  actions?: string[];
}

export type AgentInteractionChannel =
  | (JsonObject & {
      must_attempt: true;
      delivery_allowed: boolean;
      quiet_noop_allowed: false;
    })
  | (JsonObject & {
      must_attempt: false;
      delivery_allowed: false;
      quiet_noop_allowed: boolean;
    });

export interface InteractionContract extends JsonObject {
  schema_version: typeof INTERACTION_CONTRACT_SCHEMA_VERSION;
  mode: string;
  user_channel: UserInteractionChannel;
  agent_channel: AgentInteractionChannel;
  cli_channel: JsonObject;
}

const INTERACTION_CONSISTENCY_DIAGNOSTICS = {
  delivery: {code: "interaction_contract.delivery_without_attempt",
    message: "interaction_contract.agent_channel cannot allow delivery without an attempt"},
  quiet: {code: "interaction_contract.quiet_noop_conflicts_with_required_action",
    message: "interaction_contract quiet no-op conflicts with a required action"},
  terminal: {code: "interaction_contract.terminal_conflicts_with_open_action",
    message: "interaction_contract closed mode conflicts with an open action"},
  settled: {code: "interaction_contract.settled_conflicts_with_open_action",
    message: "interaction_contract settled mode conflicts with an open action"},
  spend: {code: "interaction_contract.settled_conflicts_with_spend",
    message: "interaction_contract settled mode conflicts with quota spend"},
} as const;

interface InteractionConsistencyFacts {
  mode: string;
  user_required: boolean;
  must_attempt: boolean;
  delivery_allowed: boolean;
  quiet_noop_allowed: boolean;
  spend_allowed_now: boolean;
  spend_after_validation: boolean;
}

interface PermissionFact {
  present: boolean;
  value: boolean | null;
}

export interface InteractionExecutionDecision extends JsonObject {
  schema_version: typeof INTERACTION_EXECUTION_DECISION_SCHEMA_VERSION;
  mode: string;
  must_attempt: boolean;
  delivery_allowed: boolean;
  quiet_noop_allowed: boolean;
  attempt_basis: string;
  delivery_basis: string;
  normalization_diagnostics: string[];
  primary_action?: string | null;
}

function optionalString(value: unknown, label: string): string | null {
  if (value === undefined || value === null) return null;
  if (typeof value !== "string") {
    throw new EffectRuntimeRequestError(`${label} must be a string or null`);
  }
  return value;
}

function permissionFact(
  source: JsonObject,
  field: string,
  label: string,
): PermissionFact {
  if (!Object.hasOwn(source, field)) return {present: false, value: null};
  const value = source[field];
  if (value === null) return {present: true, value: null};
  return {present: true, value: requireBoolean(value, label)};
}

function quietModeAllowsNoop(
  mode: string,
  agentScopeActions: ReadonlySet<string>,
): boolean {
  return agentScopeActions.has(mode) || [
    "monitor_quiet_skip",
    "mapped_noop_if_unchanged",
    "quota_throttled",
    "blocked_wait",
    "user_gate_cooldown_wait",
    "terminal_no_followup",
    "peer_coordination_blocked",
    "agent_monitor_only",
    "skip",
  ].includes(mode);
}

/** Select only Python-coded scalar/label views; never emulate Python str/repr here. */
export function selectPrimaryActionInstruction(
  value: unknown, mode: string, selectedWork?: JsonObject | null,
): string | null {
  const facts = requireJsonObject(value, "primary action instruction facts");
  const object = (key: string) => requireJsonObject(facts[key], `primary action ${key}`);
  const text = (source: JsonObject, key: string) => optionalString(source[key], `primary action ${key}`);
  const rows = (source: JsonObject, key: string): JsonObject[] => {
    if (!Array.isArray(source[key])) throw new EffectRuntimeRequestError(`primary action ${key} must be an array`);
    return source[key].map(item => requireJsonObject(item, `primary action ${key} item`));
  };
  const count = (source: JsonObject, key: string): number => {
    const n = source[key];
    if (typeof n !== "number" || !Number.isSafeInteger(n) || n < 0) {
      throw new EffectRuntimeRequestError(`primary action ${key} must be a nonnegative integer`);
    }
    return n;
  };
  const addressed = (source: JsonObject, label: string | null): string | null => {
    const id = text(source, "todo_id");
    return label ? (id ? `${id}: ${label}` : label) : null;
  };
  const firstCandidate = (): string | null => {
    const lane = object("agent_lane"), work = object("work_lane");
    const laneText = text(lane, requireBoolean(lane.next_step_truthy, "next_step_truthy") ? "next_step_label" : "label");
    if (laneText) {
      const lead = addressed(lane, laneText);
      if (!selectedWork?.todo_id || selectedWork.todo_id !== lane.todo_id) return lead;
      return "Keep only actions needed for the current Goal. Drop stale steps, protect unchanged behavior "
        + `and verify against current evidence. Earlier suggestion: ${lead}`;
    }
    if (work.monitor_kind === "todo_monitor_due") {
      for (const item of rows(work, "monitor_due_items")) {
        const label = text(item, "label");
        if (label) return addressed(item, label);
      }
    }
    if (work.obligation === "repair_monitor_schedule_metadata") {
      const label = text(work, "action_label"), id = text(work, "selected_todo_id");
      if (label) return id ? `${id}: ${label}` : label;
    }
    if (
      !text(work, "selected_todo_id")
      && requireStringArray(work.reason_codes, "reason_codes").includes("supervised_peer_health_alert")
    ) {
      const alertAction = text(work, "action_text") || text(facts, "recommended_action");
      if (alertAction) return alertAction;
    }
    const gate = object("capability_gate");
    if (gate.action === "run" && count(gate, "runnable_count")) {
      return `choose one of ${count(gate, "runnable_count")} capability-runnable todo(s) after steering audit`;
    }
    const selected = object("scoped_fallback"), label = text(selected, "label");
    if (label) return selected.fallback_kind === "deferred_successor_replan"
      ? addressed(selected, `replan ready deferred successor ${label}`) : label;
    const todos = object("agent_todos");
    for (const key of ["first_executable_items", "first_open_items"]) {
      for (const item of rows(todos, key)) {
        if (requireBoolean(item.actionable, "actionable") && requireBoolean(item.advancement, "advancement")) {
          const label = text(item, "label");
          if (label) return label;
        }
      }
    }
    const goal = text(facts, "goal_id");
    for (const item of rows(facts, "backlog")) {
      if (goal && text(item, "goal_id") !== goal) continue;
      const label = text(item, "label");
      if (label) return label;
    }
    const recommended = text(facts, "recommended_action");
    if (requireStringArray(work.reason_codes, "reason_codes").includes("next_action_requires_advancement") && recommended) return recommended;
    return text(work, "action_text") || text(work, "obligation_text") || recommended;
  };
  if (mode === EffectiveAction.GOVERNED_CAPABILITY_INTENT) return text(facts, "pending_intent") || "consume the validated pending capability intent";
  if (mode === EXTERNAL_OBSERVATION_MODE) return text(facts, "observation_target") ||
    "verify an observable external handle or compact writeback channel; write a compact blocker when it is absent";
  if (mode === "autonomous_replan") {
    const lifecycle = object("lifecycle");
    if (requireBoolean(lifecycle.present, "lifecycle.present")) return text(lifecycle, "action") ||
      "follow the exact Todo lifecycle recovery actions; preserve independent work and gates, and do not add links to terminal Todos or create lifecycle-only filler";
    const packet = object("replan_packet");
    if (requireBoolean(packet.settlement_only, "settlement_only")) return text(packet, "rule");
    if (requireBoolean(packet.has_required_outcome, "has_required_outcome") && requireBoolean(packet.has_successor_command, "has_successor_command")) {
      return "select one bounded next slice; prefer replan_action_packet.writeback_contract.successor_command";
    }
    return "produce one typed outcome from the host-projected replan action packet";
  }
  if (mode === EffectiveAction.MONITOR_QUIET_SKIP) return "ensure this heartbeat's idempotent quota receipt is committed, then stay quiet if unchanged; the guard records the eligible no-progress observation and an earlier heartbeat receipt does not satisfy this one";
  if (mode === EffectiveAction.AGENT_MONITOR_ONLY) return "stay quiet until a monitor is due, a verified direct reply arrives, or the work mode changes";
  if (mode === EffectiveAction.MONITOR_DUE) return text(object("work_lane"), "due_action_text") || "attempt the due monitor and write back only a material transition";
  if ((AGENT_SCOPE_FRONTIER_ACTIONS as readonly string[]).includes(mode)) return text(facts, "frontier_action") || "stay quiet until this agent has a concrete in-scope runnable todo";
  if (mode === EffectiveAction.SCOPED_USER_GATE_FALLBACK) return firstCandidate() || "surface the scoped user gate, then advance one non-gated fallback";
  if (mode === "bounded_delivery_with_user_notice" || mode === "bounded_delivery") return firstCandidate() || "advance scope-bounded work with validation";
  if (mode === "task_orchestration") {
    const contract = object("orchestration");
    const lanes = contract.child_count === null ? count(contract, "peer_count") : count(contract, "child_count");
    return contract.mode === "adaptive"
      ? `choose whether to spawn admitted child lanes (${lanes} eligible); the task coordinator reviews evidence and writes back this bundle once`
      : `activate/resume peer lanes (${lanes} eligible); the task coordinator reviews evidence and writes back this bundle`;
  }
  if (["user_gate", "user_todo_blocker_push", "user_action_required"].includes(mode)) return "wait for user/owner action after surfacing the blocker or gate";
  if (mode === EffectiveAction.OUTCOME_FLOOR_RECOVERY) return "produce the required outcome-floor evidence artifact or write the concrete blocker";
  if (mode === EffectiveAction.CAPABILITY_BRIDGE_REPAIR) return "execute interaction_contract.agent_channel.next_task_action.operation once with its real task-facing tool and exact target_ref when projected; preflight_allowed is false, and the instruction is context rather than CLI text; on success execute cli_channel.next_cli_actions[0] in the same turn and continue only when quota allows";
  if (mode === EffectiveAction.AGENT_WORKSPACE_REPAIR) {
    return text(facts, "workspace_repair_action")
      || "create or switch to an independent worktree/branch, then rerun quota guard before file edits";
  }
  if (mode === "automation_prompt_upgrade") return "update the installed automation once using the stable migration id, run its completion ack, then rerun quota guard";
  if (mode === "control_plane_self_repair") return "repair the bounded control-plane/status projection fault exposed by quota";
  if (mode === EffectiveAction.BOUNDARY_PROJECTION_REPAIR) return "repair goal_boundary.write_scope projection before attempting the selected write";
  if (mode === "mapped_noop_if_unchanged") return "confirm no new instruction/evidence/todo/stale source/safe handoff, then quiet no-op";
  return text(facts, "contract_obligation") || "do not run delivery work for this goal in this turn";
}

/**
 * One domain owner for the selected interaction mode and its execution facts.
 * Python transports bounded source facts and renders compatibility fields from
 * this decision; it does not infer a second attempt/delivery permission.
 */
export function projectInteractionExecution(value: unknown): InteractionExecutionDecision {
  const request = requireJsonObject(value, "interaction execution facts");
  if (request.schema_version !== INTERACTION_EXECUTION_FACTS_SCHEMA_VERSION) {
    throw new EffectRuntimeRequestError(
      `interaction_execution_facts.schema_version must be ${INTERACTION_EXECUTION_FACTS_SCHEMA_VERSION}`,
    );
  }
  const action = optionalString(request.effective_action, "effective_action") ?? "";
  const state = optionalString(request.state, "state") ?? "";
  const obligationValue = request.canonical_execution;
  if (obligationValue !== undefined && obligationValue !== null
      && (typeof obligationValue !== "object" || Array.isArray(obligationValue))) {
    throw new EffectRuntimeRequestError("canonical_execution must be an object or null");
  }
  const obligation = obligationValue == null ? {} : obligationValue as JsonObject;
  const attemptFact = permissionFact(
    obligation,
    "must_attempt_work",
    "canonical_execution.must_attempt_work",
  );
  const canonicalDelivery = permissionFact(
    obligation,
    "delivery_allowed",
    "canonical_execution.delivery_allowed",
  );
  const normalDelivery = permissionFact(
    request,
    "normal_delivery_allowed",
    "normal_delivery_allowed",
  );
  const recoveryDelivery = permissionFact(
    request,
    "recovery_delivery_allowed",
    "recovery_delivery_allowed",
  );
  const selfRepair = permissionFact(
    request,
    "self_repair_allowed",
    "self_repair_allowed",
  );
  const userRequired = requireBoolean(request.user_required, "user_required");
  const scopedFallback = requireBoolean(
    request.scoped_user_gate_fallback,
    "scoped_user_gate_fallback",
  );
  const notificationSuppressed = requireBoolean(
    request.user_gate_notification_suppressed,
    "user_gate_notification_suppressed",
  );
  const notifyUserOnGate = requireBoolean(
    request.notify_user_on_gate,
    "notify_user_on_gate",
  );
  const notifyUserOnOpenTodo = requireBoolean(
    request.notify_user_on_open_todo,
    "notify_user_on_open_todo",
  );
  const stopIfUnchanged = requireBoolean(
    request.stop_if_unchanged,
    "stop_if_unchanged",
  );
  const blockedSuccessorWaitObservation = requireBoolean(
    request.blocked_successor_wait_observation,
    "blocked_successor_wait_observation",
  );
  const observationRequired = requireBoolean(
    request.observation_required,
    "observation_required",
  );
  const replanRequired = requireBoolean(
    request.replan_required,
    "replan_required",
  );
  const agentScopeActions = new Set(
    requireStringArray(
      request.agent_scope_frontier_actions,
      "agent_scope_frontier_actions",
    ),
  );

  if (attemptFact.value === false && canonicalDelivery.value === true) {
    throw new EffectRuntimeRequestError(
      "canonical_execution.delivery_allowed cannot be true when must_attempt_work is false",
      "interaction_contract.delivery_without_attempt",
    );
  }

  let deliverySource = "none";
  let rawDelivery = false;
  if (canonicalDelivery.present) {
    rawDelivery = canonicalDelivery.value === true;
    deliverySource = canonicalDelivery.value === null ? "canonical_null" : "canonical";
  } else if (normalDelivery.value === true) {
    rawDelivery = true;
    deliverySource = "compatibility_normal";
  } else if (recoveryDelivery.value === true) {
    rawDelivery = true;
    deliverySource = "compatibility_recovery";
  } else if (selfRepair.value === true) {
    rawDelivery = true;
    deliverySource = "compatibility_self_repair";
  }
  let rawAttempt = attemptFact.value === true;
  if (action === EffectiveAction.GOVERNED_CAPABILITY_INTENT) {
    rawDelivery = rawAttempt;
    deliverySource = "canonical_attempt";
  }
  // Replanning has its own Host route. Attempting that route never grants
  // ordinary delivery authority, even when the canonical delivery fact is absent.

  const fixedBeforeUserGate = ([
    EffectiveAction.HEARTBEAT_SETTLED_SKIP,
    EffectiveAction.GOVERNED_CAPABILITY_INTENT,
    EffectiveAction.UNSETTLED_HOST_TURN_RECOVERY,
    EffectiveAction.AGENT_MONITOR_ONLY,
    EffectiveAction.MONITOR_DUE,
    EffectiveAction.TERMINAL_NO_FOLLOWUP,
    EffectiveAction.PEER_COORDINATION_BLOCKED,
    EffectiveAction.AUTOMATION_PROMPT_UPGRADE_REQUIRED,
  ] as readonly string[]).includes(action)
    || action === EffectiveAction.SCOPED_USER_GATE_FALLBACK || scopedFallback
    || notificationSuppressed;
  const userGateApplies = userRequired && !fixedBeforeUserGate;
  const boundedNotice = userGateApplies && rawAttempt && rawDelivery;

  let mustAttempt = rawAttempt;
  let deliveryAllowed = rawDelivery;
  if (userGateApplies && !boundedNotice) {
    mustAttempt = false;
    deliveryAllowed = false;
  }
  if (action === EffectiveAction.AUTOMATION_PROMPT_UPGRADE_REQUIRED) {
    mustAttempt = true;
  }
  if (blockedSuccessorWaitObservation) {
    mustAttempt = true;
  }

  let mode: string;
  if (action === EffectiveAction.HEARTBEAT_SETTLED_SKIP) {
    mode = "heartbeat_settled_skip";
  } else if (action === EffectiveAction.GOVERNED_CAPABILITY_INTENT) {
    mode = action;
  } else if (action === EffectiveAction.UNSETTLED_HOST_TURN_RECOVERY) {
    mode = action;
  } else if (action === EffectiveAction.AGENT_MONITOR_ONLY) {
    mode = "agent_monitor_only";
  } else if (action === EffectiveAction.MONITOR_DUE) {
    mode = "monitor_due";
  } else if (action === EffectiveAction.TERMINAL_NO_FOLLOWUP || state === "terminal_no_followup") {
    mode = "terminal_no_followup";
  } else if (action === EffectiveAction.PEER_COORDINATION_BLOCKED) {
    mode = action;
  } else if (scopedFallback && action === EffectiveAction.AGENT_WORKSPACE_REPAIR) {
    // The fallback proves gate independence, not permission to edit here.
    // Keep the selected repair and its canonical delivery boundary visible.
    mode = action;
  } else if (scopedFallback) {
    mode = "scoped_user_gate_fallback";
  } else if (notificationSuppressed) {
    mode = "user_gate_cooldown_wait";
  } else if (action === EffectiveAction.AUTOMATION_PROMPT_UPGRADE_REQUIRED) {
    mode = "automation_prompt_upgrade";
  } else if (userRequired) {
    if (boundedNotice) {
      mode = "bounded_delivery_with_user_notice";
    } else if (notifyUserOnGate || state === "operator_gate") {
      mode = "user_gate";
    } else if (notifyUserOnOpenTodo) {
      mode = "user_todo_blocker_push";
    } else {
      mode = "user_action_required";
    }
  } else if (observationRequired) {
    mode = EXTERNAL_OBSERVATION_MODE;
  } else if (replanRequired) {
    mode = "autonomous_replan";
  } else if (action === EffectiveAction.COORDINATE_TASK_BUNDLE) {
    mode = "task_orchestration";
  } else if (agentScopeActions.has(action)) {
    mode = action;
  } else if (action === EffectiveAction.MONITOR_QUIET_SKIP) {
    mode = "monitor_quiet_skip";
  } else if (recoveryDelivery.value === true || action === EffectiveAction.OUTCOME_FLOOR_RECOVERY) {
    mode = "outcome_floor_recovery";
  } else if (action === EffectiveAction.CAPABILITY_BRIDGE_REPAIR) {
    mode = "capability_bridge_repair";
  } else if (action === EffectiveAction.AGENT_WORKSPACE_REPAIR) {
    mode = action;
  } else if (action === EffectiveAction.BOUNDARY_PROJECTION_REPAIR) {
    mode = "boundary_projection_repair";
  } else if (selfRepair.value === true) {
    mode = "control_plane_self_repair";
  } else if (stopIfUnchanged) {
    mode = "mapped_noop_if_unchanged";
  } else if (deliveryAllowed) {
    mode = "bounded_delivery";
  } else if (state === "blocked_health") {
    mode = "health_blocked";
  } else if (state === "throttled") {
    mode = "quota_throttled";
  } else if (state === "waiting" || state === "focus_wait") {
    mode = "blocked_wait";
  } else {
    mode = "skip";
  }

  if (mode === "mapped_noop_if_unchanged") {
    deliveryAllowed = false;
    deliverySource = "mapped_noop";
  }
  deliveryAllowed = mustAttempt && deliveryAllowed;
  const normalizationDiagnostics: string[] = [];
  if (rawDelivery && !mustAttempt) {
    normalizationDiagnostics.push("interaction_contract.delivery_without_attempt");
  }
  const quietNoopAllowed = !userRequired && !mustAttempt && quietModeAllowsNoop(mode, agentScopeActions);
  const attemptBasis = blockedSuccessorWaitObservation
    ? "blocked_successor_observation"
    : action === EffectiveAction.AUTOMATION_PROMPT_UPGRADE_REQUIRED
      ? "automation_prompt_upgrade"
      : attemptFact.present
        ? "canonical"
        : "none";
  if (!deliveryAllowed && deliverySource !== "none") {
    deliverySource = mustAttempt ? deliverySource : "attempt_required";
  }

  const decision: InteractionExecutionDecision = {
    schema_version: INTERACTION_EXECUTION_DECISION_SCHEMA_VERSION,
    mode,
    must_attempt: mustAttempt,
    delivery_allowed: deliveryAllowed,
    quiet_noop_allowed: quietNoopAllowed,
    attempt_basis: attemptBasis,
    delivery_basis: deliverySource,
    normalization_diagnostics: normalizationDiagnostics,
  };
  // Mode-only preflight remains byte-for-byte compatible. Recovery is tested
  // before even reading instruction facts, so rejected work stays lazy.
  if (Object.hasOwn(request, "primary_action_facts")) {
    const packet = requireJsonObject(request.selection_packet, "selection packet");
    if (!actionSelectionNeedsRecovery(packet, {must_attempt: mustAttempt, delivery_allowed: deliveryAllowed})) {
      const normalWork = action === EffectiveAction.NORMAL_RUN && deliveryAllowed;
      decision.primary_action = mode === "autonomous_replan" && normalWork
        ? "Use the writeback contract to decide whether to reassess. If retaining this Todo, execute and validate it now. "
          + "Settle once with the decision, evidence and actual delivery classification."
        : selectPrimaryActionInstruction(request.primary_action_facts, mode,
            normalWork && mode === "bounded_delivery" ? jsonObject(packet.selected_todo) : null);
    }
  }
  return decision;
}

/** The scheduler and typed consumers share these rules, not independent copies. */
function interactionConsistencyIssues(facts: InteractionConsistencyFacts) {
  const {mode, user_required, must_attempt, delivery_allowed, quiet_noop_allowed} = facts;
  const spendAllowed = facts.spend_allowed_now || facts.spend_after_validation;
  const issues: Array<(typeof INTERACTION_CONSISTENCY_DIAGNOSTICS)[keyof typeof INTERACTION_CONSISTENCY_DIAGNOSTICS]> = [];
  if (delivery_allowed && !must_attempt) issues.push(INTERACTION_CONSISTENCY_DIAGNOSTICS.delivery);
  if (quiet_noop_allowed && (must_attempt || delivery_allowed || user_required)) {
    issues.push(INTERACTION_CONSISTENCY_DIAGNOSTICS.quiet);
  }
  if ((mode === "terminal_no_followup" || mode === "peer_coordination_blocked" || mode === "agent_monitor_only")
      && (user_required || must_attempt || delivery_allowed || !quiet_noop_allowed || spendAllowed)) {
    issues.push(INTERACTION_CONSISTENCY_DIAGNOSTICS.terminal);
  }
  if (mode === "heartbeat_settled_skip") {
    if (user_required || must_attempt || delivery_allowed) issues.push(INTERACTION_CONSISTENCY_DIAGNOSTICS.settled);
    if (spendAllowed) issues.push(INTERACTION_CONSISTENCY_DIAGNOSTICS.spend);
  }
  return issues;
}

function schedulerDisposition(facts: InteractionConsistencyFacts, modes: readonly string[], noticeRetry: boolean): [string, string] {
  const {mode, user_required, must_attempt, quiet_noop_allowed} = facts;
  if (mode === "terminal_no_followup") return ["terminal_stop", mode];
  if (mode === "peer_coordination_blocked") return ["peer_coordination_wait", mode];
  if (mode === "agent_monitor_only") return ["agent_monitor_only_wait", mode];
  if (user_required && !must_attempt && noticeRetry) return ["quiet_wait", "blocked_wait"];
  if (user_required && !must_attempt) return ["human_gate", "interaction_blocking_user_gate"];
  if (mode === "monitor_quiet_skip") return ["monitor_wait", "interaction_monitor_quiet_wait"];
  if (mode === "heartbeat_settled_skip") return ["settled_replay", "interaction_heartbeat_settled_replay"];
  if (mode === "successor_replan_required" && must_attempt) return ["active_work", "interaction_successor_replan_required"];
  if (modes.includes(mode)) return ["agent_scope_wait", "interaction_agent_scope_wait"];
  if (mode === "mapped_noop_if_unchanged") return ["unchanged_wait", "interaction_unchanged_wait"];
  if (must_attempt) return ["active_work", "interaction_agent_attempt_required"];
  return ["quiet_wait", quiet_noop_allowed ? "interaction_quiet_noop_allowed" : "interaction_delivery_not_allowed"];
}

/** Preserve accumulated structural diagnostics before shared consistency rules;
 * malformed public contracts produce repair advice, never scheduler authority. */
export function projectSchedulerArbitration(value: unknown): JsonObject {
  const request = requireJsonObject(value, "scheduler arbitration facts");
  if (typeof request.mode !== "string") throw new EffectRuntimeRequestError("scheduler arbitration mode must be a string");
  const mode = request.mode;
  const user = requireJsonObject(request.user_channel, "user channel facts");
  const agent = requireJsonObject(request.agent_channel, "agent channel facts");
  const cli = requireJsonObject(request.cli_channel, "CLI channel facts");
  const userPresent = requireBoolean(user.present, "user channel presence");
  const agentPresent = requireBoolean(agent.present, "agent channel presence");
  const modes = requireStringArray(request.agent_scope_frontier_actions, "agent scope frontier actions");
  const errors: string[] = [];
  if (request.schema_version !== INTERACTION_CONTRACT_SCHEMA_VERSION) errors.push("interaction_contract.schema_version_mismatch");
  if (!mode) errors.push("interaction_contract.mode_missing");
  if (!userPresent) errors.push("interaction_contract.user_channel_missing");
  if (!agentPresent) errors.push("interaction_contract.agent_channel_missing");
  const flag = (channel: JsonObject, field: string, name: string): boolean => {
    if (typeof channel[field] === "boolean") return channel[field];
    errors.push(`interaction_contract.${name}.${field}_must_be_boolean`);
    return false;
  };
  const facts: InteractionConsistencyFacts = {
    mode, user_required: flag(user, "action_required", "user_channel"),
    must_attempt: flag(agent, "must_attempt", "agent_channel"),
    delivery_allowed: flag(agent, "delivery_allowed", "agent_channel"),
    quiet_noop_allowed: flag(agent, "quiet_noop_allowed", "agent_channel"),
    spend_allowed_now: Object.hasOwn(cli, "spend_allowed_now") ? flag(cli, "spend_allowed_now", "cli_channel") : false,
    spend_after_validation: Object.hasOwn(cli, "spend_after_validation") ? flag(cli, "spend_after_validation", "cli_channel") : false,
  };
  errors.push(...interactionConsistencyIssues(facts).map(issue => issue.code));
  const [disposition, reason] = schedulerDisposition(facts, modes,
    user.non_gating_notice === true && agent.wait_source === "turn_settlement");
  const wait = exactBlockedSuccessorWait(request, disposition === "monitor_wait");
  const waiting = disposition === "agent_scope_wait" &&
      request.effective_action === AgentScopeFrontierAction.AGENT_SCOPE_WAIT ||
    disposition === "monitor_wait" && request.effective_action === EffectiveAction.MONITOR_QUIET_SKIP;
  const condition = !errors.length && waiting &&
    !facts.must_attempt && !facts.user_required && facts.quiet_noop_allowed &&
    !facts.spend_allowed_now && !facts.spend_after_validation
    ? pendingAutomaticSuccessor(request, wait) : null;
  // The resume-condition owner has verified both timestamps and a future target.
  // This private duration bounds host rechecks; it grants no execution/spend.
  const scheduled = condition?.kind === "resume_at" ? {scheduled_recheck_after_seconds: Math.ceil(Number(
    parseTodoTimestampMicros(String(condition.scheduled_for))! - parseTodoTimestampMicros(String(condition.evaluated_at))!
  ) / 1_000_000)} : {};
  const dependency = condition && ["todo_done", "monitor_changed"].includes(String(condition.kind))
    ? {pending_dependency_wait: true} : {};
  return {mode, errors: [...new Set(errors)],
    disposition: errors.length ? "consistency_repair" : disposition,
    reason_code: errors.length ? "scheduler_interaction_contract_inconsistent" : reason, ...scheduled, ...dependency};
}

function decodeUserChannel(value: unknown): UserInteractionChannel {
  const channel = requireJsonObject(value, "interaction_contract.user_channel");
  const actionRequired = requireBoolean(
    channel.action_required,
    "interaction_contract.user_channel.action_required",
  );
  const notify = requireStringLiteral(
    channel.notify,
    USER_CHANNEL_NOTIFICATION_POLICIES,
    "interaction_contract.user_channel.notify",
  );
  const nonBlocking = channel.non_blocking === undefined
    ? undefined
    : requireBoolean(
      channel.non_blocking,
      "interaction_contract.user_channel.non_blocking",
    );
  if (actionRequired && nonBlocking === true) {
    throw new EffectRuntimeRequestError(
      "interaction_contract.user_channel cannot be both required and non-blocking",
    );
  }
  if (nonBlocking === false) {
    throw new EffectRuntimeRequestError(
      "interaction_contract.user_channel.non_blocking must be true when present",
    );
  }
  const decoded: UserInteractionChannel = {
    ...channel,
    action_required: actionRequired,
    notify,
  };
  if (nonBlocking === true) decoded.non_blocking = true;
  if (channel.actions !== undefined) {
    decoded.actions = requireStringArray(
      channel.actions,
      "interaction_contract.user_channel.actions",
    );
  }
  return decoded;
}

function decodeAgentChannel(
  value: unknown,
  { userActionRequired }: { userActionRequired: boolean },
): AgentInteractionChannel {
  const channel = requireJsonObject(value, "interaction_contract.agent_channel");
  const mustAttempt = requireBoolean(
    channel.must_attempt,
    "interaction_contract.agent_channel.must_attempt",
  );
  const deliveryAllowed = requireBoolean(
    channel.delivery_allowed,
    "interaction_contract.agent_channel.delivery_allowed",
  );
  const quietNoopAllowed = requireBoolean(
    channel.quiet_noop_allowed,
    "interaction_contract.agent_channel.quiet_noop_allowed",
  );
  const issues = interactionConsistencyIssues({mode: "", user_required: userActionRequired,
    must_attempt: mustAttempt, delivery_allowed: deliveryAllowed,
    quiet_noop_allowed: quietNoopAllowed, spend_allowed_now: false, spend_after_validation: false});
  if (issues.length) throw new EffectRuntimeRequestError(issues[0]!.message);
  if (mustAttempt) {
    return {
      ...channel,
      must_attempt: true,
      delivery_allowed: deliveryAllowed,
      quiet_noop_allowed: false,
    };
  }
  return {
    ...channel,
    must_attempt: false,
    delivery_allowed: false,
    quiet_noop_allowed: quietNoopAllowed,
  };
}

/** Decode the final host-facing interaction decision at the existing Effect boundary. */
export function decodeInteractionContract(value: unknown): InteractionContract {
  const contract = requireJsonObject(value, "interaction_contract");
  if (contract.schema_version !== INTERACTION_CONTRACT_SCHEMA_VERSION) {
    throw new EffectRuntimeRequestError(
      `interaction_contract.schema_version must be ${INTERACTION_CONTRACT_SCHEMA_VERSION}`,
    );
  }
  const userChannel = decodeUserChannel(contract.user_channel);
  const agentChannel = decodeAgentChannel(
    contract.agent_channel,
    { userActionRequired: userChannel.action_required },
  );
  const mode = requireNonEmptyString(contract.mode, "interaction_contract.mode");
  const cliChannel = requireJsonObject(contract.cli_channel, "interaction_contract.cli_channel");
  const issues = interactionConsistencyIssues({mode, user_required: userChannel.action_required,
    must_attempt: agentChannel.must_attempt, delivery_allowed: agentChannel.delivery_allowed,
    quiet_noop_allowed: agentChannel.quiet_noop_allowed,
    spend_allowed_now: cliChannel.spend_allowed_now === undefined ? false
      : requireBoolean(cliChannel.spend_allowed_now, "interaction_contract.cli_channel.spend_allowed_now"),
    spend_after_validation: cliChannel.spend_after_validation === undefined ? false
      : requireBoolean(cliChannel.spend_after_validation, "interaction_contract.cli_channel.spend_after_validation")});
  if (issues.length) throw new EffectRuntimeRequestError(issues[0]!.message);
  return {
    ...contract,
    schema_version: INTERACTION_CONTRACT_SCHEMA_VERSION,
    mode,
    user_channel: userChannel,
    agent_channel: agentChannel,
    cli_channel: cliChannel,
  };
}

function readArgument(value: unknown, label: string): string | null {
  const text = optionalNonEmptyString(value, label);
  if (text?.includes("\0")) throw new EffectRuntimeRequestError(`${label} contains NUL`);
  return text;
}

/** Current executable obligations must not disappear during projection.
 * Historical readers keep their original permissive codec; this validates
 * the complete-source boundary without treating a pending read as fulfilled.
 */
export function assertInteractionRequiredReads(value: unknown): void {
  if (value === undefined) return;
  if (!Array.isArray(value)) throw new EffectRuntimeRequestError("required reads must be an array");
  for (const raw of value) {
    const read = requireJsonObject(raw, "required read");
    // Complete sources also carry prose-only obligations. Keep their original
    // instructions; only explicit executable coordinates require a command.
    if (!Object.hasOwn(read, "command") && !Object.hasOwn(read, "ordering")) continue;
    requireNonEmptyString(read.command, "required read command");
    readArgument(read.command, "required read command");
    // Reuse the existing pre-work ordering. An omitted historical coordinate
    // remains compatible; a new explicit execution order is not optional data.
    if (read.ordering !== undefined) {
      requireStringLiteral(read.ordering, ["before_work"], "required read ordering");
    }
  }
}

function shellQuote(value: string): string {
  return /^[A-Za-z0-9_./:-]+$/.test(value) ? value : `'${value.replaceAll("'", `'"'"'`)}'`;
}

/** Identify the explicit selection route before any work has been bound. */
export function hasUnboundActionSelection(cli: JsonObject | null | undefined): boolean {
  return cli?.selection_required === true && !Object.hasOwn(cli, "execution_preparation") &&
    jsonObject(cli.selection_command)?.schema_version === "action_selection_cli_command_v1";
}

/** The adaptive primary is the work identity for both reads and settlement.
 * Historical callers may supply their already-decoded text: reapplying JS
 * trim would change Python whitespace/BOM identities in persisted journals.
 */
export function selectedWorkTodo(packet: JsonObject, historicalPrimaryText?: string): JsonObject {
  const orchestration = jsonObject(packet.task_orchestration_contract) ?? {};
  const primaryTodoId = historicalPrimaryText ?? (typeof orchestration.primary_todo_id === "string"
    ? orchestration.primary_todo_id.trim() : "");
  if (orchestration.schema_version === "task_orchestration_contract_v2"
      && orchestration.mode === "adaptive" && primaryTodoId) {
    return {todo_id: primaryTodoId, source: "task_orchestration_contract.primary_todo_id"};
  }
  return jsonObject(packet.selected_todo) ?? {};
}

export function selectedWorkTodoId(packet: JsonObject): string | null {
  const selected = selectedWorkTodo(packet);
  return typeof selected.todo_id === "string" && selected.todo_id.trim() ? selected.todo_id : null;
}

// These are source-owned obligations; native material projection replaces only
// this exact generated clause, preserving other independently applicable reads.
const OUTCOME_MAINTENANCE_GUIDANCE = "When a direct user correction changes what counts as success, persist it in the matching outcome requirements before dependent work; chat, peer acknowledgements and Vision alone do not update acceptance. Use goal-acceptance refine and its complete readback. Use the owner revision route when direct user direction changes purpose or adds a new lasting responsibility in this Goal. Carry forward existing commitments and add or update its Todo in the same Goal. Use existing creation for an explicit new Goal. Surface scope conflicts. Preserve unaffected requirements, permissions and stops; explicitly reconcile conflicting retained requirements rather than declaring both satisfied. Before switching work or declaring completion, reconcile unmet outcome requirements with subsequent work; batch changed requirements/evidence reviews through refresh-state --goal-outcome-update-json or goal-acceptance refine. Reuse complete inline context; unchanged work needs no extra inspect/write. Agent review is distinct from independent checks. Scoped acceptance never replaces Goal intent. Changed requirements need a fresh guard.";
export const FULL_OUTCOME_READ_GUIDANCE = "Read the full acceptance basis and any supporting outcomes with cumulative requirements, work links and sources. " + OUTCOME_MAINTENANCE_GUIDANCE;
export const PROGRESSIVE_OUTCOME_READ_GUIDANCE = "Read the complete acceptance basis, cumulative outcome requirements, work links and current review/check states. Supporting source history, review reasoning and evidence references are available on demand from the same capture; read them when the next decision, verification or review depends on them. " + OUTCOME_MAINTENANCE_GUIDANCE;

/** Generate the shared pre-work reads after final admission. Hosts consume this
 * list; transport projections must not independently infer requirements.
 * Python supplies registered source routing, never a second admission rule.
 */
function interactionRequiredReads(request: JsonObject): JsonObject {
  if (!Array.isArray(request.required_reads)) {
    throw new EffectRuntimeRequestError("required_reads must be an array");
  }
  const reads = request.required_reads.map(value => {
    const read = requireJsonObject(value, "required read");
    readArgument(read.command, "required read command");
    return {...read};
  }).filter(read => read.command);
  const shouldRun = requireBoolean(request.should_run, "should_run");
  const deliveryAllowed = requireBoolean(request.delivery_allowed, "delivery_allowed");
  const selectionRequired = requireBoolean(request.selection_required, "selection_required");
  const hasReplan = requireBoolean(request.has_replan, "has_replan");
  const settlementOnly = requireBoolean(request.settlement_only, "settlement_only");
  const checksPresent = requireBoolean(request.goal_acceptance_checks_present, "goal_acceptance_checks_present");
  const goalId = readArgument(request.goal_id, "goal_id");
  // Semantic replan is an admitted planning attempt, even when ordinary work
  // delivery is forbidden. It still needs the original Goal and acceptance.
  if (!shouldRun || (!deliveryAllowed && !hasReplan) || selectionRequired || settlementOnly || !goalId
      || request.effective_action === EffectiveAction.GOVERNED_CAPABILITY_INTENT) {
    return {required_reads: reads};
  }
  const prefix = requireNonEmptyString(request.command_prefix, "command_prefix");
  const goalArg = shellQuote(goalId);
  const add = (command: string, source: string, reason: string) => {
    const existing = reads.find(read => read.command === command);
    if (!existing) {
      reads.push({command, source, reason, ordering: "before_work"});
      return;
    }
    // One command is one read, but it may carry multiple independently
    // applicable obligations. Merge guidance without duplicating replay.
    const current = typeof existing.reason === "string" ? existing.reason : "";
    if (!current) existing.reason = reason;
    else if (!current.includes(reason)) existing.reason = `${current} ${reason}`;
  };
  const stateFile = readArgument(request.goal_state_file, "goal_state_file");
  if (stateFile) add(`cat -- ${shellQuote(stateFile)}`, "goal_state",
    "Read full Goal intent, acceptance, stops. No summaries; failed/changed sources need a fresh guard.");
  if (request.goal_objective_present === true) add(`${prefix} --format json goal-acceptance inspect --goal-id ${goalArg}`,
    "goal_acceptance", "Use the canonical goal_objective before the older source text. Only if your adoption is missing/stale, review your own work, reconcile Todo/Vision changes, then use adopt-objective with your Agent id, exact revision/digest, own objective_work_digest and review_summary. New execution is held until your adoption. Other peers adopt independently; existing Turn settlement/release remains available. Preserve root acceptance, permissions and stops. Adopt once per objective revision, never per Turn or work/peer update. Reuse complete inline context without extra reads/writes.");
  if (checksPresent || request.goal_outcomes_present === true) add(`${prefix} --format json goal-acceptance inspect --goal-id ${goalArg}`,
    "goal_acceptance", request.goal_outcomes_present === true ? FULL_OUTCOME_READ_GUIDANCE : "Read full configured objective, non-goals and criteria with scope/revision. Scoped acceptance does not replace Goal intent or prove completion; Removed or changed checks require a fresh guard.");
  if (request.goal_acceptance_tree_present === true) add(`${prefix} --format json goal-acceptance inspect --goal-id ${goalArg}`,
    "goal_acceptance", "Use the current acceptance tree gates and metrics. Guidance alone cannot establish completion.");
  const combined = deliveryAllowed && request.effective_action === EffectiveAction.NORMAL_RUN
    && jsonObject(request.arbitration_facts)?.mode === "autonomous_replan";
  const todoId = hasReplan && !combined ? null : selectedWorkTodoId(request);
  if (todoId) add(`${prefix} --format json todo list --goal-id ${goalArg} --todo-id ${shellQuote(todoId)}`,
    "selected_todo", "Read full current requirements and status/claim. Require one matching active Todo; missing, ambiguous or changed work requires a fresh guard. A summary cannot replace this read.");
  return {required_reads: reads};
}

export function projectInteractionRequiredReads(request: JsonObject): JsonObject {
  return {...interactionRequiredReads(request), arbitration: projectSchedulerArbitration(request.arbitration_facts)};
}

/** Context routing reuses the admitted work identity; User scope remains owned
 * by the canonical Todo reader. No content confers execution authority. */
export function planInteractionWorkContext(request: JsonObject): JsonObject {
  const packet = requireJsonObject(request.packet, "packet");
  const interaction = jsonObject(packet.interaction_contract) ?? {};
  const cli = jsonObject(interaction.cli_channel) ?? {};
  const todoId = selectedWorkTodoId(packet);
  const selected = jsonObject(packet.selected_todo) ?? {};
  return {todo_id: todoId,
    selected_todo: selected.todo_id === todoId ? selected : {todo_id: todoId},
    read_user_todos: cli.selection_required !== true
      && packet.effective_action !== EffectiveAction.HEARTBEAT_SETTLED_SKIP};
}


export function assertGoalContextDelivered(channel: JsonObject): void {
  const reads = Array.isArray(channel.required_reads) ? channel.required_reads : [];
  if (reads.some(read => jsonObject(read)?.source === "goal_state")) {
    throw new EffectRuntimeRequestError("Complete Goal source is required before host dispatch");
  }
  const context = channel.work_context === undefined ? {}
    : requireJsonObject(channel.work_context, "Goal work context");
  if (context.sources !== undefined && !Array.isArray(context.sources)) {
    throw new EffectRuntimeRequestError("Goal source records must be an array");
  }
  for (const value of Array.isArray(context.sources) ? context.sources : []) {
    const source = jsonObject(value);
    if (source?.source === "goal_state" && !completeGoalNarrative(jsonObject(source.content) ?? {})) {
      throw new EffectRuntimeRequestError("Goal source content or revision is invalid");
    }
  }
}

async function readSelectedTodoContext(source: JsonObject, todoId: unknown): Promise<JsonObject> {
  if (typeof todoId !== "string" || !todoId) return {error_code: "context_source_unavailable"};
  const {readCanonicalSnapshot, CANONICAL_SNAPSHOT_PAGE_REQUEST} =
    await import("../coordination/canonical_snapshot_page.ts");
  const {normalizedTodoTextRevision} = await import("../todos/read_codec.ts");
  const matches: JsonObject[] = [];
  let after: unknown = null;
  let page: JsonObject;
  do {
    page = await readCanonicalSnapshot({schema_version: CANONICAL_SNAPSHOT_PAGE_REQUEST,
      runtime_root: requireNonEmptyString(source.runtime_root, "runtime_root"),
      goal_id: requireNonEmptyString(source.goal_id, "goal_id"),
      include_leases: false, projection_readback: null, after});
    if (page.status !== "page" || !Array.isArray(page.todos)) return {error_code: "context_source_unavailable"};
    matches.push(...(page.todos as JsonObject[]).filter(todo =>
      todo.todo_id === todoId && todo.archive_state !== "archive"));
    after = page.next;
  } while (after !== null);
  const todo = matches.length === 1 ? {...matches[0]} : null;
  if (todo !== null) {
    if (!Object.hasOwn(todo, "status")) todo.status = todo.done === true ? "done" : "open";
    if (typeof todo.text === "string") {
      const revision = normalizedTodoTextRevision(compactPythonWhitespace(todo.text));
      if (revision) todo.content_revision = revision;
    }
  }
  return {content: {ok: true, matched: matches.length === 1, ambiguous: matches.length > 1, todo,
    source: page.source_authority,
    authority_read: {source_authority: page.source_authority,
      provider_revision: (page.snapshot as JsonObject).provider_revision,
      decision_read_from_provider: true, legacy_fallback_used: false}}};
}

export async function readAndProjectInteractionWorkContext(request: JsonObject): Promise<JsonObject> {
  if (request.source_context === undefined) return projectInteractionWorkContext(request);
  if (!Array.isArray(request.required_reads) || !Array.isArray(request.source_results)) {
    throw new EffectRuntimeRequestError("context reads and source results must be arrays");
  }
  const reads = request.required_reads.map(value => requireJsonObject(value, "required read"))
    .filter(read => read.source === "selected_todo");
  if (reads.length === 0) return projectInteractionWorkContext(request);
  const source = requireJsonObject(request.source_context, "work context source");
  const selected = jsonObject(request.selected_todo);
  const observed = await readSelectedTodoContext(source, selected?.todo_id);
  return projectInteractionWorkContext({...request, source_results: [
    ...request.source_results, ...reads.map(read => ({command: read.command, ...observed})),
  ]});
}

/** Completion binds to the admitted body, including whitespace, never a live
 * reread or display prefix. Both complete contracts and historical journals
 * use this resolver; absence of the old witness retains receipt recovery. */
export function capturedTodoTextSha256(
  selected: JsonObject, contextValue: unknown, recommendedAction: unknown, todoId: unknown,
): string | null {
  if (!Object.hasOwn(selected, "text_source_verified")) return null;
  if (selected.text_source_verified !== true || selected.todo_id !== todoId) {
    throw new EffectRuntimeRequestError("Turn task source does not match its selected Todo");
  }
  const context = contextValue == null ? {} : jsonObject(contextValue);
  if (context === null || (context.sources !== undefined && !Array.isArray(context.sources))) {
    throw new EffectRuntimeRequestError("Turn completion requires its admitted full task source");
  }
  const records = (Array.isArray(context.sources) ? context.sources : [])
    .map(value => jsonObject(value)).filter(source => source?.source === "selected_todo")
    .map(source => jsonObject(jsonObject(source!.content)?.todo))
    .filter(record => record?.todo_id === todoId && typeof record?.text === "string");
  if (records.length > 1) throw new EffectRuntimeRequestError("Turn task source is ambiguous");
  let text = records.length ? records[0]!.text : undefined;
  if (text === undefined && (!Object.keys(context).length || context.selected_todo_ref === "selected_todo")) {
    text = selected.text;
    if (text == null && selected.text_ref === "action.recommended_action") text = recommendedAction;
  }
  if (typeof text !== "string" || !text) {
    throw new EffectRuntimeRequestError("Turn completion requires its admitted full task source");
  }
  return createHash("sha256").update(text, "utf8").digest("hex");
}

/** Deliver full registered sources once. Unowned mixed Goal documents remain
 * progressive reads; failed/changed sources forbid dependent work. */
export function projectInteractionWorkContext(request: JsonObject): JsonObject {
  if (request.require_full_goal_source !== undefined && typeof request.require_full_goal_source !== "boolean") {
    throw new EffectRuntimeRequestError("Goal source delivery requirement must be boolean");
  }
  if (!Array.isArray(request.required_reads) || !Array.isArray(request.source_results)) {
    throw new EffectRuntimeRequestError("context reads and source results must be arrays");
  }
  const results = request.source_results.map(value => requireJsonObject(value, "context source"));
  const selected = jsonObject(request.selected_todo) ?? {};
  const pending: JsonObject[] = [], sources: JsonObject[] = [], failures: JsonObject[] = [];
  let selectedTodoRef = false;
  let selectedTodoAuthority: string | null = null;
  let selectedTodoTextVerified = false;
  for (const value of request.required_reads) {
    const read = requireJsonObject(value, "required read");
    const matches = results.filter(result => result.command === read.command);
    if (matches.length === 0) { pending.push(read); continue; }
    const result = matches[0];
    let content = jsonObject(result.content);
    let valid = matches.length === 1 && content !== null && content.ok !== false && !result.error_code;
    let selectedTodoRecord: JsonObject | null = null;
    if (valid && read.source === "selected_todo") {
      const todo = jsonObject(content!.todo) ?? {};
      selectedTodoRecord = todo;
      const bodyMatches = typeof selected.text === "string" && todo.text === selected.text;
      const hasSnapshot = typeof selected._context_text_sha256 === "string";
      const snapshotMatches = hasSnapshot
        && typeof todo.text === "string"
        && selected._context_text_sha256 === createHash("sha256").update(todo.text, "utf8").digest("hex");
      const sourceMatchesSelection = hasSnapshot
        ? snapshotMatches
        : bodyMatches || selected._context_text_display_only === true;
      valid = content!.matched === true && content!.ambiguous !== true
        && todo.todo_id === selected.todo_id && todo.archive_state !== "archive"
        && todo.status !== "done"
        && ["status", "claimed_by"].every(field => selected[field] === undefined || selected[field] === todo[field])
        && typeof selected.content_revision === "string"
        && ENVELOPED_SHA256_PATTERN.test(selected.content_revision)
        && selected.content_revision === todo.content_revision
        && sourceMatchesSelection;
    }
    if (valid && read.source === "goal_acceptance") {
      const contract = jsonObject(content!.goal_acceptance_contract);
      const goal = jsonObject(request.source_context)?.goal_id;
      valid = hasGoalAcceptanceBasis(contract) && (contract?.acceptance_tree == null ||
        typeof goal === "string" && jsonObject(contract.acceptance_tree)?.goal_id === goal);
    }
    if (valid && read.source === "selected_todo") {
      content = compactTodoContextSource(content!);
      selectedTodoRecord = jsonObject(content.todo);
    }
    if (!valid) {
      pending.push(read);
      failures.push({source: read.source ?? read.kind, command: read.command,
        error_code: "context_source_unavailable", instruction: "Recover source and rerun the guard; cached context cannot authorize work."});
    } else if (content!.read_complete === false) {
      // A registered private agenda makes unfinished work visible each Turn,
      // but cannot fulfill the full source read or replace its requirements.
      sources.push({...read, content: content!});
      pending.push(read);
    } else if (read.source === "goal_state") {
      if (completeGoalNarrative(content!)) {
        // The inline source already binds the file and revision. Leave the
        // executable read only on outstanding obligations.
        const {command: _command, ...delivered} = read;
        sources.push({...delivered,
          reason: content!.full_source === true
            ? `${String(read.reason ?? "")} This registered source delivers the complete original Goal file inline, bound to its full-file revision; canonical Todo reads retain task authority.`
            : `${String(read.reason ?? "")} This registered source delivers all text outside explicitly generated Todo regions inline, with full-file revision and excluded-region lineage; exact canonical Todo reads own task state/claims.${content!.excluded_monitor_receipts ? " Recognized historical Monitor receipt lines retain source lineage instead of repeating their encoded bodies; the original file remains available for receipt recovery." : ""}`,
          content: content!});
      } else {
        pending.push(read);
        if (Object.hasOwn(content!, "excluded_todo_regions") || Object.hasOwn(content!, "full_source")) failures.push({
          source: read.source, command: read.command, error_code: "context_source_unavailable",
          instruction: "Recover complete Goal source and rerun the guard; malformed region lineage cannot fulfill it.",
        });
      }
    } else {
      if (read.source === "selected_todo" && typeof selectedTodoRecord?.text === "string") {
        // Bind completion to the admitted full source, before body deduplication
        // or display compaction. Provider-wide revisions also change for notes
        // and unrelated work; those do not replace this task's requirements.
        selectedTodoTextVerified = true;
      }
      if (read.source === "selected_todo" && typeof selected.text === "string"
          && selectedTodoRecord?.text === selected.text
          && selectedTodoRecord?.todo_id === selected.todo_id) {
        // Reuse only the duplicate body. The exact canonical record may carry
        // continuation, relations and authority metadata absent from the hot view.
        selectedTodoRef = true;
        const sourceTodo = Object.fromEntries(Object.entries(selectedTodoRecord)
          .filter(([key, value]) => {
            if (key === "text" || key === "todo_id" || value === null || value === undefined) return false;
            const selectedRole = selected.role;
            const roleSection = selectedRole === "agent" ? "Agent Todo"
              : selectedRole === "user" ? "User Todo" : null;
            if ((key === "archive_state" && value === "active")
                || (key === "done" && value === false)
                || (key === "source_section" && value === roleSection)) return false;
            const selectedValue = selected[key];
            return selectedValue === undefined
              || JSON.stringify(selectedValue) !== JSON.stringify(value);
          })) as JsonObject;
        const fullAuthorityRead = jsonObject(content!.authority_read);
        const authorityRead = fullAuthorityRead && typeof fullAuthorityRead.source_authority === "string"
          ? `${fullAuthorityRead.source_authority}@${String(fullAuthorityRead.provider_revision ?? "unknown")}`
          : fullAuthorityRead;
        if (Object.keys(sourceTodo).length === 0) {
          selectedTodoAuthority = typeof authorityRead === "string"
            ? authorityRead
            : JSON.stringify(authorityRead ?? {}) ?? "{}";
        } else {
          sources.push({source: read.source ?? "selected_todo", content: {
            todo: sourceTodo,
            ...(fullAuthorityRead ? {authority_read: fullAuthorityRead} : {}),
          }});
        }
      } else {
        sources.push({...read, content: content!});
      }
    }
  }
  if (request.require_full_goal_source === true) {
    assertGoalContextDelivered({required_reads: pending, work_context: {sources}});
  }
  const dispatch = jsonObject(request.hook_dispatch);
  const unavailable = projectTurnStartUnavailableContext(dispatch);
  const users = jsonObject(request.user_todos);
  if (users?.error_code) failures.push({source: "user_todos", error_code: users.error_code,
    instruction: "Recover current User obligations and rerun the guard."});
  const includeUserTodos = users && !users.error_code
    && (!Array.isArray(users.todos) || users.todos.length > 0 || users.authority_read != null);
  return {...(request.require_full_goal_source === true ? {source_delivery_profile: "complete_goal_v1"} : {}),
    required_reads: pending, work_context: {complete: failures.length === 0,
    ...(selectedTodoTextVerified ? {selected_todo_text_verified: true} : {}),
    ...(selectedTodoRef ? {selected_todo_ref: "selected_todo"} : {}),
    ...(selectedTodoAuthority ? {selected_todo_authority: selectedTodoAuthority} : {}),
    ...(sources.length ? {sources} : {}),
    ...(unavailable ? {unavailable_context: unavailable} : {}),
    ...(includeUserTodos ? {user_todos: compactTodoContextSource(users!)} : {}), ...(failures.length ? {failures} : {}),
    instruction: "Read current sources and pending required_reads before work. Do not repeat this guard's fulfilled pre-work reads. " +
      "Use a bounded working brief of evidenced progress/change, current blockers, next work, acceptance and stops. " +
      "Missing comparison evidence is unknown, not unchanged; summaries cannot replace full requirements. " +
      "Recheck freshness before later actions; unavailable or changed sources need recovery and a fresh guard. Context grants no authority."}};
}
