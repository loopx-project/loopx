/** Steward conversation binding, background session, and portfolio monitor admission.
 *
 * Pure Managed LoopX session identity, turn admission, retry, and sandbox policy
 * live in ./managed_session_admission.ts; PR signal monitoring lives in
 * ./steward_signal_monitor.ts. Compatibility re-exports are retained below while
 * callers migrate to the owning modules.
 */
import { createHash } from "node:crypto";
import {isDeepStrictEqual} from "node:util";
import type { JsonObject } from "../runtime_decode.ts";
import { jsonObject, requireJsonObject, requireNonEmptyString } from "../runtime_decode.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { ENVELOPED_SHA256_PATTERN } from "../content_digest.ts";
import {
  boundConversationExecutorMatches,
  goalAgentConversationIdentity,
  qualifiedFlexibleStewardPoolSession,
  resolveConversationScope,
} from "./conversation_scope.ts";
import {
  planStewardMonitorPresets,
  projectStewardMonitorPresets,
  STEWARD_MONITOR_MAX_CADENCE_MINUTES,
  STEWARD_MONITOR_MIN_CADENCE_MINUTES,
  STEWARD_STANDARD_MONITOR_PRESETS,
} from "./steward_monitor_presets.ts";
import { monitorObservation } from "./monitor_observation_hash.ts";
import {
  admitMonitorRestartRecovery,
  admitReportQuotaRecovery,
  admitReportSelectionRecovery,
  admitReportTimeoutRecovery,
  reportSettlementOnly,
  sameReportRequestField,
} from "./steward_report_recovery.ts";
import {
  admitManagedSessionIdentity,
  admitManagedSessionTurn,
  canonicalNativeTaskSandboxPolicy,
  managedSessionHostForSession,
  observeManagedWork,
} from "./managed_session_admission.ts";
import {
  detectStewardPrArchitectureAlerts,
  normalizeStewardSignalMonitorScope,
  observeStewardSignalMonitor,
} from "./steward_signal_monitor.ts";

export {
  admitManagedSessionIdentity,
  admitManagedSessionTurn,
  canonicalNativeTaskSandboxPolicy,
  detectStewardPrArchitectureAlerts,
  normalizeStewardSignalMonitorScope,
  observeManagedWork,
  observeStewardSignalMonitor,
  projectStewardMonitorPresets,
  STEWARD_STANDARD_MONITOR_PRESETS,
};

export const STEWARD_MANAGED_ACTOR_SCHEMA = "loopx_steward_managed_actor_v0";
export const STEWARD_BACKGROUND_SESSION_PREFIX = "steward.background.";
export const STEWARD_BACKGROUND_CHANNEL_PREFIX = "manager.external.steward.background.";
const AGENT_ID = "steward";

function text(value: unknown, name: string, expression?: RegExp): string {
  const result = requireNonEmptyString(value, name);
  if (result.length > 200 || (expression && !expression.test(result))) {
    throw new EffectRuntimeRequestError(`invalid ${name}`);
  }
  return result;
}

export function stewardBackgroundSessionId(bindingId: string): string {
  const id = text(bindingId, "binding identity", /^[a-f0-9]{24}$/);
  return `${STEWARD_BACKGROUND_SESSION_PREFIX}${id}`;
}

function validateStewardBackgroundCarrier(carrierRaw: unknown, bindingId: string, parentContext: JsonObject): JsonObject {
  const carrier = requireJsonObject(carrierRaw, "steward background carrier Session");
  const bgContext = requireJsonObject(carrier.steward_background_context, "steward background carrier authority");
  if (carrier.session_id !== stewardBackgroundSessionId(bindingId)
      || carrier.channel_id !== `${STEWARD_BACKGROUND_CHANNEL_PREFIX}${bindingId}`
      || carrier.goal_id !== "loopx-manager"
      || carrier.session_mode !== "managed_runtime"
      || carrier.status === "closed"
      || carrier.project_context != null
      || carrier.steward_context != null
      || carrier.managed_agent_id != null
      || bgContext.kind !== "bound_steward"
      || bgContext.audience !== "bound_owner"
      || bgContext.grant !== "portfolio_read"
      || (parentContext.kind !== undefined && bgContext.kind !== parentContext.kind)
      || (parentContext.audience !== undefined && bgContext.audience !== parentContext.audience)
      || (parentContext.grant !== undefined && bgContext.grant !== parentContext.grant)
      || ["binding_id", "source_ref", "provider_ref", "operator_ref", "project_ref"].some(
        key => bgContext[key] !== parentContext[key])) {
    throw new EffectRuntimeRequestError("the steward background watch carrier Session is invalid");
  }
  return carrier;
}

export function normalizeStewardManagedActor(value: unknown): JsonObject {
  const row = requireJsonObject(value, "managed steward identity");
  const fields = ["schema_version", "goal_id", "goal_instance_id", "agent_id", "session_id", "source_ref", "creation_operation_id"];
  if (Object.keys(row).some(key => !fields.includes(key)) || row.schema_version !== STEWARD_MANAGED_ACTOR_SCHEMA
      || row.agent_id !== AGENT_ID) throw new EffectRuntimeRequestError("invalid managed steward identity");
  return {schema_version: STEWARD_MANAGED_ACTOR_SCHEMA,
    goal_id: text(row.goal_id, "managed Goal", /^[a-z0-9][a-z0-9._-]{0,119}$/),
    // Ordinary registries have no source-session lifetime token. Preserve
    // null, as the existing native Goal/Agent binding contract does; never
    // fabricate a token. Source-session registries retain their exact token.
    goal_instance_id: row.goal_instance_id === null ? null : text(row.goal_instance_id, "managed Goal lifetime"), agent_id: AGENT_ID,
    session_id: text(row.session_id, "original steward Session", /^[a-f0-9]{32}$/),
    source_ref: text(row.source_ref, "original steward source", /^[a-f0-9]{24}$/),
    creation_operation_id: text(row.creation_operation_id, "managed Goal creation")};
}

/** Supported native host metadata, never authorization or a request to switch hosts. */
export function observeStewardNativeExecutor(params: JsonObject): JsonObject {
  const binding = requireJsonObject(params.binding, "steward binding");
  const session = requireJsonObject(params.session, "original steward Session");
  const supported = (session.agent_id === "codex" && (binding.executor_endpoint_id === "codex"
    || qualifiedFlexibleStewardPoolSession(binding, session)))
    || (session.agent_id === "antigravity"
      && (binding.executor_endpoint_id === "codex" || binding.executor_endpoint_id === "antigravity")
      && qualifiedFlexibleStewardPoolSession({...binding, executor_endpoint_id: "codex"}, session));
  return {execution_available: supported, ...(!supported ? {execution_error_code: "unsupported_executor"} : {})};
}

export function stewardManagedBasis(params: JsonObject, executing = false) {
  const binding = requireJsonObject(params.binding, "steward binding");
  const session = requireJsonObject(params.session, "original steward Session");
  const context = requireJsonObject(session.steward_context, "original steward authority");
  const observation = requireJsonObject(params.observation, "current provider observation");
  const id = text(binding.binding_id, "binding identity", /^[a-f0-9]{24}$/);
  const source = text(context.source_ref, "steward source", /^[a-f0-9]{24}$/);
  const hasCarrier = params.carrier_session != null;
  if (hasCarrier && jsonObject(params.request)?.work_kind !== "monitor") {
    throw new EffectRuntimeRequestError("steward background carrier is reserved for observation-only monitor work");
  }
  const carrier = hasCarrier ? validateStewardBackgroundCarrier(params.carrier_session, id, context) : null;
  if (binding.context_kind !== "steward" || binding.grant !== "portfolio_read" || binding.enabled !== true
      || binding.audience === "group" || observeStewardNativeExecutor(params).execution_available !== true
      || session.goal_id !== "loopx-manager"
      || session.session_mode === "attached_host" || session.status === "closed"
      || session.channel_id !== `manager.external.native.${id}.${source}`
      || !executing && !hasCarrier && (session.active_turn_id || params.queued_turn_count !== 0)) {
    throw new EffectRuntimeRequestError("prepare the original idle private steward, retaining its current work");
  }
  for (const key of ["binding_id", "provider_ref", "operator_ref", "project_ref"]) {
    if (context[key] !== binding[key]) throw new EffectRuntimeRequestError("steward authority changed");
  }
  if (observation.verified !== true || observation.transport_ref !== binding.transport_ref
      || observation.provider_ref !== binding.provider_ref || observation.operator_ref !== binding.operator_ref) {
    throw new EffectRuntimeRequestError("the original provider and owner must be verified");
  }
  const workspace = requireNonEmptyString(params.workspace_path, "private steward workspace");
  const sessionId = text(session.session_id, "original steward Session", /^[a-f0-9]{32}$/);
  const goalId = `steward-agent-${id}`;
  const creation = `steward-managed:${id}:${source}`;
  const goal = params.goal == null ? null : requireJsonObject(params.goal, "native steward Goal");
  if (goal && (goal.goal_id !== goalId || goal.workspace_path !== workspace || goal.creation_operation_id !== creation)) {
    throw new EffectRuntimeRequestError("the target Goal belongs to another creation or workspace");
  }
  const actor = binding.managed_actor == null ? null : normalizeStewardManagedActor(binding.managed_actor);
  if (actor && (!goal || actor.goal_id !== goalId || actor.session_id !== sessionId || actor.source_ref !== source
      || actor.creation_operation_id !== creation || actor.goal_instance_id !== goal.goal_instance_id
      || !Array.isArray(goal.registered_agents) || !goal.registered_agents.includes(AGENT_ID))) {
    throw new EffectRuntimeRequestError("the prepared steward identity or its original Goal lifetime is unavailable");
  }
  return {binding, session, id, source, workspace, sessionId, goalId, creation, goal, actor, carrier};
}

/** Bind an internal host dispatch to the prepared actor and original Core Turn.
 * This is conversation admission only; the native quota/Turn owner still
 * decides whether this exact work can run and commits its result.
 */
export function admitStewardManagedTurn(params: JsonObject): JsonObject {
  const turn = params.turn == null ? null : requireJsonObject(params.turn, "current Chat Turn");
  const current = stewardManagedBasis(params, turn !== null);
  if (!current.actor || !current.goal || params.goal_active !== true) {
    throw new EffectRuntimeRequestError("the original prepared steward Goal must be active");
  }
  const request = requireJsonObject(params.request, "native steward Turn request");
  const expectedHost = managedSessionHostForSession(current.session) ?? "codex-app-server";
  const fields = ["operation", "host", "actor", "turn_instance_id", "todo_id", "validation_command", "work_kind",
    "monitor_deadline", "monitor_lease_version", "monitor_restart_recovery", "report_window_id", "report_subscription_revision", "resume_turn_key", "report_quota_recovery", "report_timeout_recovery"];
  if (Object.keys(request).some(key => !fields.includes(key))
      || request.operation !== "native_turn" || request.host !== expectedHost
      || ![undefined, "native_turn", "monitor", "report"].includes(request.work_kind as string | undefined)
      || JSON.stringify(normalizeStewardManagedActor(request.actor)) !== JSON.stringify(current.actor)
      || typeof request.turn_instance_id !== "string" || !/^[A-Za-z0-9._:-]{1,160}$/.test(request.turn_instance_id)
      || request.todo_id !== null && (typeof request.todo_id !== "string" || !/^todo_[A-Za-z0-9_-]{1,100}$/.test(request.todo_id))) {
    throw new EffectRuntimeRequestError("native work must retain the exact prepared steward identity");
  }
  if (request.validation_command !== null && (!Array.isArray(request.validation_command)
      || request.validation_command.length < 1 || request.validation_command.length > 100
      || request.validation_command.some(value => typeof value !== "string" || !value || value.includes("\0") || value.length > 10000))) {
    throw new EffectRuntimeRequestError("the host's native validator must be a bounded argv");
  }
  admitReportSelectionRecovery(params, request, current.sessionId);
  admitReportQuotaRecovery(params, request, current.session);
  admitReportTimeoutRecovery(params, request, current.session);
  if (current.carrier !== null) {
    const rawCarrierQueued = params.carrier_queued_turn_count ?? 0;
    if (!Number.isSafeInteger(rawCarrierQueued) || Number(rawCarrierQueued) < 0) {
      throw new EffectRuntimeRequestError("invalid steward background carrier queue count");
    }
    const carrierQueuedCount = Number(rawCarrierQueued);
    admitMonitorRestartRecovery(params, request, current.carrier, current.sessionId, carrierQueuedCount);
    if (turn === null) {
      if (current.carrier.active_turn_id || carrierQueuedCount !== 0) {
        throw new EffectRuntimeRequestError("the steward background watch carrier is busy; retain its current observation");
      }
    } else if (turn.session_id !== current.carrier.session_id || turn.turn_id !== current.carrier.active_turn_id
        || !["starting", "running"].includes(String(turn.status)) || turn.origin !== "native_loopx"
        || turn.loopx_execution !== true || JSON.stringify(turn.loopx_request) !== JSON.stringify(request)) {
      throw new EffectRuntimeRequestError("the original native Chat Turn no longer owns execution");
    }
  } else {
    admitMonitorRestartRecovery(params, request, current.session);
    if (turn && (turn.session_id !== current.sessionId || turn.turn_id !== current.session.active_turn_id
        || !["starting", "running"].includes(String(turn.status)) || turn.origin !== "native_loopx"
        || turn.loopx_execution !== true || JSON.stringify(turn.loopx_request) !== JSON.stringify(request))) {
      throw new EffectRuntimeRequestError("the original native Chat Turn no longer owns execution");
    }
  }
  const monitor = params.monitor_todo == null ? null : requireJsonObject(params.monitor_todo, "native monitor");
  const observationOnly = request.work_kind === "monitor";
  if (monitor && !observationOnly) {
    throw new EffectRuntimeRequestError("a native watch must retain its no-model observation transport");
  }
  if (observationOnly && (!monitor || !isStewardNativeMonitorTodo(monitor)
      || monitor.todo_id !== request.todo_id || monitor.status !== "open"
      || typeof request.monitor_deadline !== "string" || request.monitor_deadline !== monitor.next_due_at
      || !Number.isSafeInteger(request.monitor_lease_version) || Number(request.monitor_lease_version) < 0)) {
    throw new EffectRuntimeRequestError("observation-only execution requires the original native watch Todo");
  }
  if (request.work_kind === "report") {
    const window = requireJsonObject(params.report_window, "original report window");
    const subscription = requireJsonObject(params.report_subscription, "current report subscription");
    const todo = requireJsonObject(params.report_todo, "original report Todo");
    const recovery = params.report_settlement_recovery == null ? null
      : requireJsonObject(params.report_settlement_recovery, "native original report recovery");
    const settlementOnly = reportSettlementOnly(params, request, todo);
    if (request.validation_command === null || subscription.enabled !== true || subscription.profile_preset !== "portfolio-progress"
        || subscription.route_ref !== `steward-private:${current.id}:${current.source}`
        || subscription.effective_revision !== request.report_subscription_revision
        || window.subscription_revision !== request.report_subscription_revision
        || window.window_id !== request.report_window_id || window.goal_id !== current.actor.goal_id
        || window.agent_id !== current.actor.agent_id || todo.todo_id !== request.todo_id
        || todo.target_key !== window.window_id || todo.claimed_by !== AGENT_ID
        || todo.action_kind !== "generate_periodic_report" || !(todo.status === "open" && !recovery || settlementOnly)) {
      throw new EffectRuntimeRequestError("report execution requires the original live subscription, window and task");
    }
    if (request.resume_turn_key !== undefined) {
      if (typeof request.resume_turn_key !== "string" || !ENVELOPED_SHA256_PATTERN.test(request.resume_turn_key)) {
        throw new EffectRuntimeRequestError("report recovery requires the original native Turn key");
      }
      // An already accepted worker retains its ordinary active-Turn fence.
      // Before acceptance, qualify one exact transport refusal against native
      // history. This code is emitted only before turn/start publication by
      // the first-party launch owner; absent events or a timeout do not qualify.
      if (!turn) {
        const proof = requireJsonObject(params.report_launch_recovery, "original launch rejection");
        const original = requireJsonObject(proof.original, "original rejected Chat Turn");
        const prior = requireJsonObject(original.loopx_request, "original rejected request");
        const result = requireJsonObject(requireJsonObject(original.response, "original response").native_loopx, "native rejection");
        const journal = requireJsonObject(proof.inspection, "canonical original Turn inspection");
        const retained = requireJsonObject(proof.journal, "canonical rejected native Turn");
        const failure = requireJsonObject(retained.host_failure, "recorded pre-publication rejection");
        const receipt = requireJsonObject(retained.receipt, "recorded host failure receipt");
        const decision = requireJsonObject(journal.recovery_decision, "original native recovery decision");
        const effects = requireJsonObject(journal.recorded_effects, "original native effects");
        const invocation = requireJsonObject(result.effects, "original invocation effects");
        const keys = Object.keys(request).filter(key => key !== "resume_turn_key");
        if (original.session_id !== current.sessionId || original.origin !== "native_loopx"
            || original.loopx_execution !== true || original.status !== "completed"
            || original.delta_count !== 0 || original.upstream_turn_id !== null
            || Object.keys(prior).length !== keys.length
            || keys.some(key => !Object.hasOwn(prior, key) || !sameReportRequestField(key, prior[key], request[key]))
            || result.schema_version !== "loopx_turn_execution_v0" || result.ok !== false
            || result.mode !== "run_once" || result.status !== "failed" || result.result_kind !== "host_failure"
            || result.reason !== "first-party Host runtime rejected: stale_goal_authority"
            || result.resume_turn_key !== request.resume_turn_key
            || proof.turn_key !== request.resume_turn_key || retained.turn_key !== request.resume_turn_key
            || retained.status !== "failed" || retained.result_kind !== "host_failure"
            || retained.reason !== result.reason || retained.host_result != null
            || retained.host_attempt_count !== 1 || failure.kind !== "contract_rejected"
            || failure.schema_version !== "loopx_turn_host_failure_v0" || failure.attempt !== 1 || failure.retryable !== false
            || JSON.stringify(result.host_failure) !== JSON.stringify(retained.host_failure)
            || receipt.failed_phase !== "host_execute"
            || !Array.isArray(retained.completed_phases) || retained.completed_phases.length !== 0
            || invocation.host_invoked !== true || invocation.state_written !== false
            || invocation.quota_spent !== false || invocation.scheduler_acknowledged !== false
            || journal.schema_version !== "loopx_turn_journal_inspection_v1" || journal.ok !== true
            || journal.goal_matches !== true || journal.owner_matches !== true || journal.turn_key_matches !== true
            || journal.journal_consistent !== true || journal.journal_status !== "failed"
            || !Array.isArray(journal.completed_phases) || journal.completed_phases.length !== 0
            || proof.host_attempt_count !== 1 || proof.generation_present !== false
            || effects.host_invoked !== null || effects.state_written !== false
            || effects.quota_spent !== false || effects.scheduler_acknowledged !== false
            || decision.action !== "continue" || decision.reinvoke_host !== true || decision.resume_from !== "host_execute") {
          throw new EffectRuntimeRequestError("report launch recovery is not proven safe by the original native rejection");
        }
      }
    } else if (params.report_launch_recovery != null) {
      throw new EffectRuntimeRequestError("launch recovery must retain the original native Turn key");
    }
  } else if (request.report_window_id !== undefined || request.report_subscription_revision !== undefined
      || request.resume_turn_key !== undefined || params.report_settlement_recovery != null
      || params.report_frozen_contract_recovery != null || params.report_launch_recovery != null) {
    throw new EffectRuntimeRequestError("report fields belong only to an original calendar report");
  }
  let refreshScope = false;
  let rebindContext = false;
  if (turn) {
    const scope = requireJsonObject(params.scope, "original steward scope observation");
    if (typeof scope.current !== "string" || !scope.current) {
      throw new EffectRuntimeRequestError("the original portfolio scope is unavailable");
    }
    if (current.session.manager_authorization_scope_id !== scope.current) {
      // Preparing this actor added exactly its own registered Goal. Admit that
      // known creation without forking the original native conversation. Any
      // other inventory/lifetime or selected-scope change retains the existing
      // external-conversation isolation boundary.
      const knownSelfRegistration = current.binding.goal_scope === "all_registered"
        && scope.without_actor && current.session.manager_authorization_scope_id === scope.without_actor;
      // A due report or steward native follow-up may enter only the existing
      // context-preparation owner. It must discard old model context before
      // strict execution admission; this phase never updates the saved scope
      // hash or permits a model call.
      const supportsContextRebind = request.work_kind === "report"
        || request.work_kind === "native_turn" || request.work_kind === undefined;
      rebindContext = !knownSelfRegistration && current.binding.goal_scope === "all_registered"
        && supportsContextRebind && params.preparing_model_context === true;
      if (!knownSelfRegistration && !observationOnly && !rebindContext) {
        throw new EffectRuntimeRequestError("the original portfolio changed beyond the prepared steward creation");
      }
      // A pure native watch uses only the fresh scoped reader and cannot
      // invoke, reuse or mutate model context. Other changes leave the model's
      // old scope hash untouched so its existing isolation owner still wins.
      refreshScope = Boolean(knownSelfRegistration);
    }
  }
  return {actor: current.actor, workspace_path: current.workspace, host: expectedHost,
    refresh_original_scope: refreshScope, observation_only: observationOnly,
    ...(rebindContext ? {context_rebind_required: true} : {})};
}

export const STEWARD_MONITOR_TARGET = "steward-portfolio-watch";

function isStewardMonitorTodo(row: JsonObject): boolean {
  return row.target_key === STEWARD_MONITOR_TARGET && row.task_class === "continuous_monitor"
    && row.claimed_by === AGENT_ID && (row.watch_only === true || row.watch_only === "true");
}

function isStewardNativeMonitorTodo(row: JsonObject): boolean {
  if (row.target_key === STEWARD_MONITOR_TARGET) return isStewardMonitorTodo(row);
  return row.task_class === "continuous_monitor" && row.claimed_by === AGENT_ID
    && typeof row.target_key === "string"
    && !row.target_key.startsWith("managed-session-watch.")
    && !row.target_key.startsWith("steward-monitor-followup:")
    && /^[A-Za-z0-9][A-Za-z0-9._:-]{0,119}$/.test(row.target_key);
}

/** The monitor Todo is the configuration authority; the binding stores no toggle. */
export function planStewardMonitor(params: JsonObject): JsonObject {
  const current = stewardManagedBasis(params, true);
  if (!current.actor || !current.goal || (params.operation === "enable" && params.presets == null && params.goal_active !== true)) {
    throw new EffectRuntimeRequestError("prepare the original active steward first");
  }
  if (!["enable", "pause"].includes(String(params.operation))
      || !Number.isSafeInteger(params.cadence_minutes)
      || Number(params.cadence_minutes) < STEWARD_MONITOR_MIN_CADENCE_MINUTES
      || Number(params.cadence_minutes) > STEWARD_MONITOR_MAX_CADENCE_MINUTES
      || !Array.isArray(params.todos)) {
    throw new EffectRuntimeRequestError(
      `select a monitor operation and a cadence of ${STEWARD_MONITOR_MIN_CADENCE_MINUTES}..${STEWARD_MONITOR_MAX_CADENCE_MINUTES} minutes`,
    );
  }
  const todos = params.todos.map(value => requireJsonObject(value, "native Todo"));
  const {primaryTodo, plannedPresets} = planStewardMonitorPresets({
    actor: current.actor,
    operation: String(params.operation),
    cadence_minutes: Number(params.cadence_minutes),
    todos,
    presets: params.presets,
    enable_standard_presets: params.enable_standard_presets,
    authorized_goals: params.authorized_goals,
    goal_active: params.goal_active === true,
  });
  const planId = createHash("sha256").update(JSON.stringify([
    current.actor, params.operation, params.cadence_minutes, primaryTodo, plannedPresets,
  ])).digest("hex");
  return {schema_version: "loopx_steward_monitor_plan_v0", plan_id: planId,
    actor: current.actor, operation: params.operation, cadence_minutes: params.cadence_minutes,
    target_key: STEWARD_MONITOR_TARGET, todo: primaryTodo, presets: plannedPresets, model_invoked: false};
}

/** Hash observed material fields, not collection clocks or the monitor's own bookkeeping. */
export function observeStewardPortfolio(params: JsonObject): JsonObject {
  const context = requireJsonObject(params.context, "current portfolio observation");
  if (!Array.isArray(params.goal_ids) || !Array.isArray(context.goals)) {
    throw new EffectRuntimeRequestError("the complete authorized portfolio is unavailable");
  }
  const expected = [...params.goal_ids].map(String).sort();
  const goals = context.goals.map(value => requireJsonObject(value, "observed Goal"));
  if (JSON.stringify(goals.map(row => String(row.goal_id)).sort()) !== JSON.stringify(expected)) {
    throw new EffectRuntimeRequestError("the portfolio observation omitted authorized Goals");
  }
  const facts = goals.filter(row => row.goal_id !== params.actor_goal_id)
    .sort((a, b) => String(a.goal_id).localeCompare(String(b.goal_id)))
    .map(row => Object.fromEntries(["goal_id", "goal_instance_id", "activation_state", "quality",
      "attention", "progress", "goal_lifecycle", "agents", "deliveries"].map(key => [key, row[key] ?? null])));
  return {...monitorObservation(facts, params.previous_hash),
    coverage: context.coverage ?? null, observed_goal_count: goals.length,
    own_monitor_bookkeeping_excluded: true};
}


export function planStewardManagedMode(params: JsonObject): JsonObject {
  const current = stewardManagedBasis(params);
  if (!Number.isSafeInteger(params.binding_revision) || Number(params.binding_revision) < 0) {
    throw new EffectRuntimeRequestError("current conversation revision is required");
  }
  // A creation by this exact operation can be recovered after bootstrap or
  // registration loses its response. Mutable Goal state is checked above,
  // not included in the immutable pre-creation consent basis.
  const fingerprint = [current.id, current.binding.provider_ref, current.binding.operator_ref,
    current.binding.project_ref, current.source, current.sessionId, current.session.upstream_thread_id ?? null,
    current.workspace, params.binding_revision, params.runtime_profile ?? null];
  const planId = createHash("sha256").update(JSON.stringify(fingerprint)).digest("hex");
  return {schema_version: "loopx_steward_managed_mode_plan_v0", plan_id: planId,
    binding_id: current.id, session_id: current.sessionId, goal_id: current.goalId,
    agent_id: AGENT_ID, creation_operation_id: current.creation, workspace_path: current.workspace,
    already_prepared: current.actor !== null, model_invoked: false, scheduling_enabled: false,
    execution_authority_granted: false};
}

export function bindStewardManagedActor(params: JsonObject): JsonObject {
  const current = stewardManagedBasis(params);
  const goal = current.goal;
  if (!goal || !Array.isArray(goal.registered_agents) || !goal.registered_agents.includes(AGENT_ID)) {
    throw new EffectRuntimeRequestError("native Goal and Agent registration must be read back before binding");
  }
  return normalizeStewardManagedActor({schema_version: STEWARD_MANAGED_ACTOR_SCHEMA,
    goal_id: current.goalId, goal_instance_id: goal.goal_instance_id, agent_id: AGENT_ID,
    session_id: current.sessionId, source_ref: current.source, creation_operation_id: current.creation});
}

/** The Loop selects host access. Directory hints coordinate work between peers.
 * A write still requires the same admitted task, current lease and actual checkout.
 */
