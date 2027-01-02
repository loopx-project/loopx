/** Source-bound Managed LoopX Session identity, turn admission, retry, and host sandbox policy.
 *
 * Identity preparation grants no execution. Host policy maps only the original
 * already-admitted Turn and existing approval. Goal bootstrap, registration,
 * scheduling and execution retain their owners; a prepared identity never
 * advertises a running monitor or enabled host.
 */
import {queuedAutomaticBinding} from "../turn_driver/chat_turn_acceptance.ts";
import { createHash } from "node:crypto";
import {posix, win32} from "node:path";
import {isDeepStrictEqual} from "node:util";
import type { JsonObject } from "../runtime_decode.ts";
import { jsonObject, requireJsonObject, requireNonEmptyString } from "../runtime_decode.ts";
import { floorEpochSecondsMicros, parseIsoTimestamp, parseTodoTimestampMicros } from "../runtime_timestamp.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { BARE_SHA256_PATTERN, ENVELOPED_SHA256_PATTERN } from "../content_digest.ts";
import { unresolvedHostStart, unstartedHost } from "../turn_driver/turn_journal_effect_readback.ts";
import {
  goalAgentConversationIdentity,
  resolveConversationScope,
} from "./conversation_scope.ts";
import {readDelegationReviewFrontierRevision} from "../work_items/replan_semantics.ts";
import {repeatableTurnStart} from "../capability_hooks.ts";
import {matchesReplanAttempt, recoverableProgress} from "./managed_progress.ts";
import {EffectiveAction} from "../quota/effective_action.generated.ts";
import {isQuotaExhaustedHostFailure, quotaCooldownSeconds} from "../quota/run_decision.ts";
import {turnPlanWorkSource} from "../quota/turn_envelope.ts";
import {projectGoalCreationExecutionRequest} from "../goals/creation_execution.ts";
import { monitorObservation } from "./monitor_observation_hash.ts";
import {
  type ManagedAttemptSlot,
  type ManagedRetryDecision,
  computeManagedQuotaAttempt,
  evaluateManagedRetryDelay,
  isManagedPreDispatchFailure,
  isManagedPreHostRefusalCode,
  isManagedPreHostZeroEffectFailure,
  isManagedRefusedBeforeHost,
  isManagedRepeatableFailure,
  isManagedRestartInterruptedTurn,
  isManagedUnboundSelectionRejection,
  managedTransientBackoffSeconds,
  nextManagedRetryOperation,
  parseManagedAttemptSlot,
} from "./managed_attempt_ledger.ts";
import {
  admitMonitorRestartRecovery,
  admitReportQuotaRecovery,
  admitReportSelectionRecovery,
  admitReportTimeoutRecovery,
  reportSettlementOnly,
} from "./steward_report_recovery.ts";

function codexTaskPermission(mode: unknown): boolean {
  return mode === "read_only" || mode === "workspace_write" || mode === "unrestricted_explicit";
}

const OAR_MANAGED_AGENT_ENDPOINTS = new Set(["agy-cli", "claude-code", "pi", "opencode"]);
const OAR_MANAGED_RUNTIME_IDS = new Set(["antigravity", "claude", "pi", "opencode"]);

function managedEndpoint(agent: unknown) {
  if (agent === "codex") return {host: "codex-app-server", adapter: "codex_app_server"} as const;
  if (typeof agent === "string" && OAR_MANAGED_AGENT_ENDPOINTS.has(agent)) {
    return {host: "oar", adapter: "oar_runtime"} as const;
  }
  return null;
}

export function managedSessionHostForSession(session: JsonObject) {
  const endpoint = managedEndpoint(session.agent_id);
  return endpoint && session.executor_endpoint_id === session.agent_id && session.adapter_kind === endpoint.adapter
    ? endpoint.host : null;
}

function requireDeliveryWorktree(params: JsonObject, agentId: unknown): void {
  const decision = requireJsonObject(params.workspace_repair, "managed workspace admission");
  const guard = requireJsonObject(decision.workspace_guard, "independent worktree guard");
  if (typeof agentId !== "string" || decision.should_run !== true || decision.effective_action !== EffectiveAction.AGENT_WORKSPACE_REPAIR
      || decision.workspace_repair_allowed !== true || guard.agent_id !== agentId
      || guard.action !== "move_to_independent_worktree" || guard.required_workspace !== "independent_git_worktree"
      || guard.blocks_delivery !== true || guard.current_workspace !== "canonical_checkout"
      || (guard.repository_source !== "goal.repo" && !(guard.repository_source === "selected_todo.task_repository"
        && typeof guard.task_repository === "string" && guard.task_repository === params.registered_repository))) {
    throw new EffectRuntimeRequestError("the managed Goal cannot prepare this delivery worktree");
  }
}

/** Reconnecting transports never proves a read. A failed reader must present
 * its own client id in addition to the committed turn, then read again. */
function reconnectProofMatches(move: JsonObject): boolean {
  const stored = jsonObject(move.reconnect_evidence);
  if (!stored || !Array.isArray(stored.tail) || stored.session_id !== move.session_id
      || stored.turn_id !== move.reconnect_after_turn_id) return false;
  const last = jsonObject(stored.tail.at(-1));
  if (!last || last.turn_id !== stored.turn_id) return false;
  if (move.failed_read_client_turn_id === undefined) {
    return last.role === "agent" && stored.status === "completed";
  }
  const first = jsonObject(stored.tail.at(-2));
  return typeof move.failed_read_client_turn_id === "string" && !!move.failed_read_client_turn_id.trim()
    && stored.client_turn_id === move.failed_read_client_turn_id && stored.origin === "web"
    && stored.status === "failed" && typeof stored.completed_at === "string" && !!stored.completed_at.trim()
    && stored.same_request === true && stored.delta_count === 0 && stored.has_response === false && stored.turn_messages === 2
    && first?.role === "user" && first.turn_id === stored.turn_id && last.role === "error"
    && (stored.error_code === "usage_limit_exceeded" || stored.error_code === "quota_exhausted"
      || stored.error_code === "model_auth_unavailable");
}

/** Registration and current Goal lifetime are observed by the host, never by
 * a message or the selected executor/model. This creates no scheduling grant. */
export function admitManagedSessionIdentity(params: JsonObject): JsonObject {
  const goal = requireJsonObject(params.goal, "original registered Goal");
  let identity: JsonObject;
  try {
    identity = goalAgentConversationIdentity({goal_id: goal.goal_id, managed_agent_id: params.managed_agent_id});
  } catch {
    throw new EffectRuntimeRequestError("select an exact registered Goal and Agent");
  }
  if (params.goal_active !== true || !Array.isArray(goal.registered_agents)
      || !goal.registered_agents.includes(identity.managed_agent_id)
      || goal.goal_instance_id != null && (typeof goal.goal_instance_id !== "string"
        || !/^[A-Za-z0-9._-]{1,160}$/.test(goal.goal_instance_id))
      || params.workspace_path !== goal.workspace_path) {
    throw new EffectRuntimeRequestError("the managed Agent must belong to the active local Goal and workspace");
  }
  // A directory-bound executor needs its delivery checkout before the first
  // native thread exists. Only the normal workspace repair decision permits it.
  if (params.opening_worktree !== undefined) {
    const opening = requireJsonObject(params.opening_worktree, "managed opening");
    if (params.session != null || params.request != null || params.turn != null || params.handoff !== undefined
        || typeof opening.executor !== "string" || !OAR_MANAGED_AGENT_ENDPOINTS.has(opening.executor)
        || goal.registered_agents.length < 2
        || opening.goal_instance_id !== (goal.goal_instance_id ?? null)
        || typeof opening.session_id !== "string" || !/^[a-f0-9]{32}$/.test(opening.session_id)) {
      throw new EffectRuntimeRequestError("the initial managed workspace requires the original new member Session");
    }
    requireDeliveryWorktree(opening, identity.managed_agent_id);
    return {...identity, goal_instance_id: goal.goal_instance_id ?? null, prepare_worktree: true};
  }
  if (params.session != null) {
    const session = requireJsonObject(params.session, "original managed Session");
    const sessionHost = managedSessionHostForSession(session);
    if (resolveConversationScope(session).kind !== "owner_goal"
        || session.project_context != null || session.steward_context != null
        || session.session_mode !== "managed_runtime" || sessionHost === null
        || session.upstream_mode === "goal"
        || session.status === "closed" || session.goal_id !== goal.goal_id
        || (session.goal_instance_id ?? null) !== goal.goal_instance_id
        || session.managed_agent_id !== identity.managed_agent_id
        || session.managed_workspace_path !== goal.workspace_path || session.channel_id !== identity.channel_id) {
      throw new EffectRuntimeRequestError("the original managed Agent Session identity is unavailable");
    }
  }
  if (params.handoff !== undefined) {
    const source = requireJsonObject(params.session, "original managed Session");
    const move = requireJsonObject(params.handoff, "managed executor handoff");
    const host = managedSessionHostForSession(source);
    const target = typeof move.executor === "string" && OAR_MANAGED_AGENT_ENDPOINTS.has(move.executor);
    const reconnect = move.reconnect_after_turn_id !== undefined;
    if (!reconnect && (move.reconnect_evidence !== undefined || move.failed_read_client_turn_id !== undefined)) {
      throw new EffectRuntimeRequestError("only a reconnection may carry turn evidence");
    }
    if (reconnect) {
      const history = source.upstream_context_history;
      const prior = Array.isArray(history) ? jsonObject(history.at(-1)) : null;
      // Only the just-published handoff may replace a missing transport.
      // Even an explicit pause supersedes that original session version.
      if (host !== "oar" || !target || move.executor !== source.agent_id || move.permission_only !== undefined
          || prior?.agent_id !== "codex" || prior.handoff_at !== source.updated_at || source.continue_goal != null
          || typeof source.upstream_thread_id !== "string" || !source.upstream_thread_id.trim()
          || typeof prior.thread_id !== "string" || !prior.thread_id.trim() || source.upstream_thread_id === prior.thread_id
          || source.managed_subscription != null
          || typeof move.reconnect_after_turn_id !== "string" || !/^[a-f0-9]{32}$/.test(move.reconnect_after_turn_id)
          || !reconnectProofMatches(move)
          || source.agent_model_id !== move.agent_model_id || source.requested_agent_model_id !== move.agent_model_id
          || (source.requested_agent_reasoning_effort ?? null) !== move.agent_reasoning_effort) {
        throw new EffectRuntimeRequestError("only the unchanged handoff receiver may reconnect");
      }
    }
    // Handoff changes the executor. Only task admission can require a new checkout.
    const workspaceIntact = source.managed_worktree === undefined
      ? source.managed_worktree_registration === undefined && source.managed_worktree_source === undefined
        && source.managed_worktree_home === undefined
      : typeof source.managed_worktree === "string" && hasWorktreeRegistration(source);
    const handoffStatusOk = source.status === "ready"
      || (source.status === "resume_failed" && !reconnect && move.permission_only !== true);
    if (move.goal_id !== goal.goal_id || move.goal_instance_id !== (goal.goal_instance_id ?? null)
        || move.managed_agent_id !== identity.managed_agent_id
        || typeof move.session_id !== "string" || !/^[a-f0-9]{32}$/.test(move.session_id)
        || source.session_id !== move.session_id || !handoffStatusOk || source.active_turn_id != null
        || typeof move.if_session_updated_at !== "string" || !move.if_session_updated_at
        || source.updated_at !== move.if_session_updated_at || !workspaceIntact || source.parked_native_working != null
        || (host !== "codex-app-server" && host !== "oar")
        || source.upstream_mode !== (host === "oar" ? "default" : "chat")
        || move.from_executor !== source.agent_id
        || (move.permission_only === true
          && (move.executor !== "codex" || source.agent_id !== "codex" || move.subscription_slot !== undefined))
        || (!target && move.executor !== "codex")
        || move.confirm_unrestricted !== (move.if_permission_mode === "unrestricted_explicit")
        || (target ? move.if_permission_mode !== "unrestricted_explicit" : !codexTaskPermission(move.if_permission_mode))
        || (target && move.subscription_slot !== undefined) || params.request != null || params.turn != null) {
      throw new EffectRuntimeRequestError("handoff requires the unchanged idle managed member and a confirmed local executor");
    }
    return {...identity, goal_instance_id: goal.goal_instance_id ?? null, executor: move.executor,
      ...(reconnect && {reconnect_after_turn_id: move.reconnect_after_turn_id})};
  }
  return {...identity, goal_instance_id: goal.goal_instance_id ?? null};
}

function hasWorktreeRegistration(session: JsonObject): boolean {
  return typeof session.managed_worktree_registration === "string"
    && BARE_SHA256_PATTERN.test(session.managed_worktree_registration);
}

function lastExecutorHandoff(session: JsonObject) {
  const history = session.upstream_context_history;
  const previous = Array.isArray(history) ? jsonObject(history.at(-1)) : null;
  const source = managedEndpoint(previous?.agent_id);
  if (!previous || !source || previous.agent_id === session.agent_id
      || typeof previous.thread_id !== "string" || !previous.thread_id
      || typeof session.upstream_thread_id !== "string" || !session.upstream_thread_id
      || previous.thread_id === session.upstream_thread_id) return null;
  const at = typeof previous.handoff_at === "string" ? parseTodoTimestampMicros(previous.handoff_at) : null;
  return {previous, source, at};
}

// Legacy attempts can lack both observations. Every recorded binding must agree.
function matchesAttemptThread(prior: JsonObject, thread: unknown): boolean {
  return [prior.accepted_thread_id, prior.source_thread_id].every(id =>
    id === undefined || (typeof id === "string" && !!id && id === thread));
}

/** The immediately preceding executor may differ. Never change the
 * revision set, checkout or actor and never authorize a task replay. */
function sameWorkAfterHandoff(session: JsonObject, request: JsonObject, prior: JsonObject, receiverStart?: bigint): boolean {
  const move = lastExecutorHandoff(session);
  if (!move || !matchesAttemptThread(prior, move.previous.thread_id)
      || !isDeepStrictEqual(prior.loopx_request, {...request, host: move.source.host})) return false;
  const {previous, source, at: cutover} = move;
  const history = session.upstream_context_history;
  // Original cutovers recorded only the endpoint. Within one transport
  // we must know the interruption preceded this particular handoff.
  if (previous.handoff_at === undefined) return source.host !== request.host
    && (receiverStart === undefined || Array.isArray(history) && history.length === 1);
  const end = typeof prior.completed_at === "string" ? parseTodoTimestampMicros(prior.completed_at) : null;
  return end !== null && cutover !== null && end <= cutover
    && (receiverStart === undefined || cutover <= receiverStart);
}

function unboundSelection(prior: JsonObject, request: JsonObject, basis: JsonObject, moved: boolean,
                          unclaimed = false): boolean {
  const event = jsonObject(basis.selection_event), choice = jsonObject(event?.agent_selection);
  const completed = prior.status === "completed" && isDeepStrictEqual(jsonObject(prior.response)?.native_loopx, event);
  const interrupted = moved && prior.status === "interrupted" && prior.response === null;
  const effects = jsonObject(event?.effects);
  const rejectedChoice = completed && event?.error_code === "turn_todo_selection_rejected"
    && choice?.host_invoked === true && typeof choice.todo_id === "string" && !!choice.todo_id
    && isManagedUnboundSelectionRejection(event, choice.todo_id);
  // A read-only proposal can outlive its quota snapshot. Re-enter selection
  // from the original offer only with an exact trace and no worker effects.
  const staleChoice = completed && !moved && !!event
    && (event.error_code === "quota_canonical_source_changed" || (unclaimed && event.error_code === undefined))
    && event.selection_rejection === undefined && effects?.state_written === false
    && prior.delta_count === 0 && prior.upstream_turn_id === null
    && choice?.host_invoked === true && typeof choice.todo_id === "string"
    && Object.hasOwn(jsonObject(request.advancement_choices) ?? {}, choice.todo_id);
  const unselected = event?.selection_required === undefined && event?.turn_instance_id === undefined;
  const cadenceReservedSelection = completed && choice?.host_invoked === true
    && basis.selection_quota_recovery !== true
    && (event?.error_code === "action_selection_required"
      || (unselected && event?.error_code === undefined && choice.todo_id === null)
      || rejectedChoice);
  if (!event || !(completed || interrupted) || prior.has_error !== false || prior.error_code !== null
      || typeof prior.started_at !== "string"
      // A verified handoff can interrupt selection before the first output.
      || (typeof prior.first_event_at !== "string"
          && !(interrupted && prior.first_event_at === null && event.error_code === "interrupted"))
      || event.ok !== false || event.schema_version !== "loopx_turn_execution_v0" || event.mode !== "run_once"
      || event.effects_scope !== "current_invocation"
      || (!rejectedChoice && !staleChoice && choice?.todo_id !== null)
      || !effects || Object.keys(effects).length !== 4 || typeof effects.state_written !== "boolean"
      || effects.scheduler_acknowledged !== false || effects.quota_spent !== false
      || effects.host_invoked !== choice?.host_invoked || (event.replayed != null && event.replayed !== false)
      || !Object.keys(event).every(k => ["ok", "schema_version", "mode", "effects", "effects_scope",
        "agent_selection", "error_code", "quota_reset_seconds", "selection_required", "selection_rejection",
        "turn_instance_id", "replayed", "turn_start_capability_hook_dispatch"].includes(k))
      || !repeatableTurnStart(event, completed, cadenceReservedSelection))
    return false;
  if (choice.host_invoked === false) {
    return completed && unselected && Object.keys(choice).length === 2 && event.quota_reset_seconds === undefined
      && event.selection_rejection === undefined
      && (event.error_code === "quota_canonical_source_changed" || event.error_code === "goal_authority_unavailable");
  }
  return choice.host_invoked === true
    && Object.keys(choice).every(k => ["host_invoked", "todo_id", "usage"].includes(k))
    && (((rejectedChoice || staleChoice) && unselected && event.quota_reset_seconds === undefined)
      || (event.selection_rejection === undefined
        && (unselected && (event.error_code === undefined || event.error_code === "quota_exhausted"
            || (interrupted && event.error_code === "interrupted"))
          || event.error_code === "action_selection_required" && event.selection_required === true
            && event.turn_instance_id === request.turn_instance_id)));
}

function matchesTurnJournal(entry: JsonObject | null): entry is JsonObject {
  return entry?.schema_version === "loopx_turn_journal_inspection_v1" && entry.ok === true
    && entry.goal_matches === true && entry.owner_matches === true && entry.turn_key_matches === true;
}

/** The same failed worker receipt and ledger must qualify for both
 * direct retries and a new choice following a rejected selector. */
function quotaWorkerRefusal(
  actor: JsonObject, todoId: string, result: JsonObject, basis: JsonObject,
): boolean {
  const receipt = jsonObject(result.receipt), lineage = jsonObject(receipt?.lineage);
  const eligibility = jsonObject(receipt?.commit_eligibility);
  const inspection = jsonObject(basis.inspection), recorded = jsonObject(inspection?.recorded_effects);
  return repeatableTurnStart(result, true) && isQuotaExhaustedHostFailure(result)
    && result.quota_slot_spend_count === 0
    && typeof result.resume_turn_key === "string" && ENVELOPED_SHA256_PATTERN.test(result.resume_turn_key)
    && receipt?.turn_key === result.resume_turn_key && receipt.status === "failed"
    && receipt.result_kind === "host_failure" && receipt.failed_phase === "host_execute"
    && isDeepStrictEqual(receipt.completed_phases, [])
    && eligibility?.writeback === false && eligibility.quota_spend === false && eligibility.scheduler_ack === false
    && lineage !== null && lineage.goal_id === actor.goal_id && lineage.agent_id === actor.agent_id && lineage.todo_id === todoId
    && basis.journal === "zero_write"
    && matchesTurnJournal(inspection)
    && inspection.journal_consistent === true && inspection.journal_status === "failed"
    && isDeepStrictEqual(inspection.completed_phases, [])
    && recorded?.state_written === false && recorded.quota_spent === false && recorded.scheduler_acknowledged === false;
}

/** Both selectors must pass their own admission checks. The remaining
 * admission slot can follow a quota reset, or a verified executor handoff
 * between the two selections or after both of them. */
function selectionRetry(session: JsonObject, request: JsonObject, prior: JsonObject, basis: JsonObject,
                        sameRequest: boolean): boolean {
  const source = jsonObject(basis.selection_source);
  const instance = String(request.turn_instance_id).slice(0, -".precommit-retry".length);
  const end = typeof source?.completed_at === "string" ? parseTodoTimestampMicros(source.completed_at) : null;
  const start = typeof prior.started_at === "string" ? parseTodoTimestampMicros(prior.started_at) : null;
  if (!source || prior.status !== "completed" || source.session_id !== session.session_id
      || source.origin !== "native_loopx" || source.client_turn_id !== "managed." + instance.slice("managed-session.".length)
      || end === null || start === null || end >= start) return false;
  const original = {...request, turn_instance_id: instance};
  if (source.response != null) {
    const result = jsonObject(jsonObject(source.response)?.native_loopx);
    const choice = jsonObject(result?.agent_selection), effects = jsonObject(result?.effects);
    const actor = jsonObject(request.actor), choices = jsonObject(request.advancement_choices);
    return sameRequest && isDeepStrictEqual(source.loopx_request, original)
      && source.automatic_advancement === true && source.delta_count === 0
      && jsonObject(basis.selection_event)?.error_code === "action_selection_required"
      && !!result && isManagedRepeatableFailure(source, result) && result.replayed === false
      && effects?.state_written === false && effects.host_invoked === true
      && effects.quota_spent === false && effects.scheduler_acknowledged === false
      && choice?.host_invoked === true && typeof choice.todo_id === "string"
      && !!choices && Object.hasOwn(choices, choice.todo_id) && !!actor
      && quotaWorkerRefusal(actor, choice.todo_id, result, source);
  }
  if (sameRequest) {
    return sameWorkAfterHandoff(session, original, source, start)
      || (basis.selection_quota_recovery === true && isDeepStrictEqual(source.loopx_request, original));
  }
  // The caller proved sameWorkAfterHandoff for the second attempt. Require
  // a dated cutover and the same previous host for both selectors.
  const history = session.upstream_context_history;
  const previous = Array.isArray(history) ? jsonObject(history.at(-1)) : null;
  const completed = typeof prior.completed_at === "string" ? parseTodoTimestampMicros(prior.completed_at) : null;
  return typeof previous?.handoff_at === "string" && completed !== null && start <= completed
    && isDeepStrictEqual(source.loopx_request, {...jsonObject(prior.loopx_request), turn_instance_id: instance});
}

/** A historical observation, never retry permission. The ledger must separately
 * prove that the entire handoff generation has no other activity. */
function unstartedHandoffReview(session: JsonObject, request: JsonObject, basis: JsonObject): boolean {
  const base = request.turn_instance_id;
  if (request.host !== "oar" || request.work_kind !== "native_turn" || request.todo_id !== null
      || typeof base !== "string" || !/^managed-session\.replan\.[a-f0-9]{40}$/u.test(base)
      || !Array.isArray(basis.attempts) || !basis.attempts.length) return false;
  let last: bigint | null = null;
  for (const [index, value] of basis.attempts.entries()) {
    const attempt = jsonObject(value);
    const prior = jsonObject(attempt?.prior);
    const result = jsonObject(jsonObject(prior?.response)?.native_loopx);
    const instance = index === 0 ? base : `${base}.quota-retry.${index}`;
    if (!prior || prior.session_id !== session.session_id || prior.origin !== "native_loopx"
        || prior.automatic_advancement !== true || prior.loopx_execution !== true
        || prior.client_turn_id !== "managed." + instance.slice("managed-session.".length)
        || !isDeepStrictEqual(prior.loopx_request, {...request, turn_instance_id: instance})
        || !result || result.agent_selection != null || result.turn_start_capability_hook_dispatch == null
        || (index === 0 && result.resume_turn_key == null)
        || !refusedReviewStart(prior, attempt?.journal)) return false;
    for (const time of [prior.created_at, prior.started_at, prior.first_event_at, prior.completed_at]) {
      const at = typeof time === "string" ? parseTodoTimestampMicros(time) : null;
      if (at === null || (last !== null && at < last)) return false;
      last = at;
    }
  }
  return true;
}

/** Recheck all current work constraints for each bounded retry. */
function retryBeforeStart(session: JsonObject, request: JsonObject, basis: JsonObject): boolean {
  const prior = jsonObject(basis.prior);
  const response = jsonObject(prior?.response);
  const result = jsonObject(response?.native_loopx);
  const effects = jsonObject(result?.effects);
  const actor = requireJsonObject(request.actor, "managed actor");
  const instance = String(request.turn_instance_id);
  const operation = instance.slice("managed-session.".length);
  const attempt = prior?.status === "failed" && operation.endsWith(".precommit-retry")
    ? operation.slice(0, -".precommit-retry".length) : operation;
  const oarInputRefusal = request.host === "oar" && basis.oar_prestart_refusal === true
    && result?.error_code === "input_too_large"
    && typeof prior?.upstream_turn_id === "string" && prior.upstream_turn_id.length > 0;
  if (session.continue_goal !== true || request.work_kind !== "native_turn"
      || request.creation_request !== undefined || !instance.startsWith("managed-session.")
      || !prior || prior.session_id !== session.session_id || prior.client_turn_id !== "managed." + operation
      || prior.origin !== "native_loopx" || prior.loopx_execution !== true
      || prior.delta_count !== 0 || (prior.upstream_turn_id != null && !oarInputRefusal)
      || basis.before_start !== true
      || !matchesReplanAttempt(prior.automatic_advancement, request, attempt, basis.obligation)) return false;
  const codex = request.host === "codex-app-server";
  const sameRequest = isDeepStrictEqual(prior.loopx_request, request);
  const automatic = prior.automatic_advancement === true && basis.journal === "absent" && basis.obligation == null
    && request.registered_watch === undefined && request.idle_delegation === undefined
    && request.held_frontier_bypass === undefined
    && operation.startsWith("advancement.") && (request.advancement_choices !== undefined || request.todo_id != null)
    && session.status === "ready" && session.active_turn_id == null;
  const moved = automatic && sameWorkAfterHandoff(session, request, prior);
  if (!moved && !matchesAttemptThread(prior, session.upstream_thread_id)) return false;
  if (basis.selection_event !== undefined) {
    const receiver = operation.endsWith(".precommit-retry");
    // An older untyped failure with a verified missing claim can use
    // only the primary precommit slot, never a handoff or a quota retry.
    const unclaimed = !receiver && sameRequest && prior.claim_missing === true;
    // Only a first, read-only choice invalidated by its source can be
    // reconsidered immediately. unboundSelection still verifies the trace.
    const reconsider = basis.cooled === false && !receiver && sameRequest
      && result?.error_code === "quota_canonical_source_changed"
      && typeof jsonObject(result.agent_selection)?.todo_id === "string";
    return (basis.cooled === true || reconsider) && automatic && (sameRequest || moved)
      && request.advancement_choices !== undefined
      && /^advancement\.choice\.[a-f0-9]{40}(?:\.progress\.[1-9][0-9]*)?(?:\.precommit-retry)?$/u.test(operation)
      && (receiver
        ? selectionRetry(session, request, prior, basis, sameRequest)
        : basis.selection_source === undefined && basis.selection_quota_recovery === undefined)
      && unboundSelection(prior, request, basis, moved, unclaimed);
  }
  if (basis.cooled !== true) return false;
  if (!sameRequest && !moved) {
    // The current checkout and Goal lifetime have already been admitted.
    // An automatic attempt that never started may predate checkout isolation.
    // Only that one directory change is allowed, never a different revision.
    // Before the origin flag, only the automatic path supplied a choice
    // set, validated by requireAdvancementChoices. Explicit IDs are arbitrary.
    const legacyChoice = prior.automatic_advancement === undefined && request.advancement_choices !== undefined;
    if (!codex || basis.journal !== "absent" || basis.obligation != null || (!legacyChoice && prior.automatic_advancement !== true)
        || request.registered_watch !== undefined || !operation.startsWith("advancement.")
        || (request.advancement_choices === undefined && request.todo_id === null)
        || typeof session.managed_worktree !== "string" || actor.workspace_path !== session.managed_worktree
        || !hasWorktreeRegistration(session)
        || !isDeepStrictEqual(prior.loopx_request, {
          ...request, actor: {...actor, workspace_path: session.managed_workspace_path},
        })) return false;
  }
  const changed = result?.error_code === "quota_canonical_source_changed";
  const refused = isManagedPreHostRefusalCode(result?.error_code);
  if (!sameRequest && moved && !refused) return false;
  if (prior.status === "failed") {
    if (prior.first_event_at !== null || prior.response !== null || prior.upstream_turn_id !== null
        || basis.journal !== "absent" || operation.endsWith(".admission-retry")) return false;
    // Chat starts its worker before opening native context. Only the intact
    // queued → failed trace qualifies before_start. Never infer it from error text.
    if (prior.error_code === "runtime_error" || prior.error_code === "execution_worker_exited") {
      return automatic && sameRequest && typeof prior.started_at === "string"
        && parseManagedAttemptSlot(operation, {review: false, choices: request.advancement_choices !== undefined})?.is_primary === true;
    }
    return codex && prior.error_code === "model_auth_unavailable" && prior.started_at === null;
  }
  if (!result || !effects || !isManagedRepeatableFailure(prior, result)) return false;
  if (result.error_code === "stale_goal_authority") {
    // The journal still blocks replay. Only a refused launch corroborated by
    // the original idle thread and Quota can offer a fresh admission once.
    const launch = jsonObject(basis.refused_launch), original = jsonObject(basis.observation);
    const current = jsonObject(basis.inspection);
    return codex && sameRequest && prior.automatic_advancement === true && basis.obligation == null
      && (session.upstream_context_history == null || isDeepStrictEqual(session.upstream_context_history, []))
      && /^advancement\.[a-f0-9]{40}(?:\.progress\.[1-9][0-9]*)?$/.test(operation)
      && request.registered_watch === undefined && request.advancement_choices === undefined
      && typeof request.todo_id === "string" && !!request.todo_id && result.agent_selection == null
      && result.effects_scope === "current_invocation" && result.receipt == null && result.result_kind == null
      && result.status == null && result.quota_slot_spend_count == null && basis.journal === "unknown"
      && isDeepStrictEqual(effects, {host_invoked: null, state_written: null, quota_spent: null, scheduler_acknowledged: null})
      && typeof basis.idle_thread === "string" && !!basis.idle_thread && session.upstream_thread_id === basis.idle_thread
      && typeof result.resume_turn_key === "string" && ENVELOPED_SHA256_PATTERN.test(result.resume_turn_key)
      && launch?.source_thread_id === basis.idle_thread && launch.turn_key === result.resume_turn_key
      && launch.attempts === 1 && launch.result_present === false
      && launch.settlement_phase === "open" && launch.recorded === false
      && original?.scope === "original_turn" && original.status === "observed" && unresolvedHostStart(original)
      && matchesTurnJournal(current)
      && isDeepStrictEqual(current.host_attempt_usage, {recorded_attempts: 1, measurements: [], unobserved_attempts: 1})
      && unresolvedHostStart(current);
  }
  // Admission already bound the host to this session. A refusal before any
  // model started has the same evidence on all hosts. Only legacy Codex
  // lock failures may use the original checkout migration above.
  if (refused) {
    if ((changed || !codex) && ((!sameRequest && !moved) || prior.automatic_advancement !== true)) return false;
    return isManagedRefusedBeforeHost(result, effects, basis.journal);
  }
  if (effects.state_written !== false
      || effects.quota_spent !== false || effects.scheduler_acknowledged !== false) return false;
  const receipt = jsonObject(result.receipt), lineage = jsonObject(receipt?.lineage);
  const eligibility = jsonObject(receipt?.commit_eligibility);
  const inspection = jsonObject(basis.inspection), recovery = jsonObject(inspection?.recovery_decision);
  const zeroWriteHostFailure = basis.journal === "zero_write"
    && effects.host_invoked === true && result.status === "failed" && result.result_kind === "host_failure"
    && result.replayed === false && result.quota_slot_spend_count === 0 && result.agent_selection == null
    && eligibility?.writeback === false && eligibility.quota_spend === false && eligibility.scheduler_ack === false
    && typeof result.resume_turn_key === "string" && ENVELOPED_SHA256_PATTERN.test(result.resume_turn_key)
    && receipt?.turn_key === result.resume_turn_key && receipt.status === "failed" && receipt.result_kind === "host_failure"
    && receipt.failed_phase === "host_execute" && isDeepStrictEqual(receipt.completed_phases, [])
    && lineage?.goal_id === actor.goal_id && lineage?.agent_id === actor.agent_id
    && matchesTurnJournal(inspection)
    && inspection.journal_consistent === true && inspection.journal_status === "failed"
    && isDeepStrictEqual(inspection.completed_phases, []) && recovery?.action === "continue" && recovery.retry_failed === true
    && recovery.can_continue === true && recovery.reinvoke_host === true && recovery.resume_from === "host_execute";
  if (oarInputRefusal) {
    const matchesWork = basis.obligation != null
      ? lineage?.replan_obligation_id === basis.obligation
      : (request.registered_watch === undefined && request.advancement_choices === undefined
        && typeof request.todo_id === "string" && !!request.todo_id
        && /^advancement\.[a-f0-9]{40}(?:\.progress\.[1-9][0-9]*)?$/u.test(operation)
        && lineage?.todo_id === request.todo_id && lineage?.replan_obligation_id == null);
    return sameRequest && prior.automatic_advancement === true && zeroWriteHostFailure && matchesWork
      && isDeepStrictEqual(inspection?.recorded_effects, {
        host_invoked: null, state_written: false, quota_spent: false, scheduler_acknowledged: false,
      })
      && isDeepStrictEqual(inspection?.effects, []);
  }
  if (!codex) return false;
  return basis.obligation != null && zeroWriteHostFailure
    && typeof basis.idle_thread === "string" && !!basis.idle_thread && session.upstream_thread_id === basis.idle_thread
    && lineage?.replan_obligation_id === basis.obligation;
}

/** A bound retry can move with the task only when the failed attempt
 * falls inside the outgoing executor's recorded tenure. */
function boundQuotaHandoff(session: JsonObject, request: JsonObject, prior: JsonObject, nowMs: number): boolean {
  const history = session.upstream_context_history;
  if (!Array.isArray(history) || typeof jsonObject(history.at(-1))?.handoff_at !== "string"
      || !Number.isSafeInteger(nowMs) || !sameWorkAfterHandoff(session, request, prior, BigInt(nowMs) * 1000n)) return false;
  const start = typeof prior.started_at === "string" ? parseTodoTimestampMicros(prior.started_at) : null;
  const end = typeof prior.completed_at === "string" ? parseTodoTimestampMicros(prior.completed_at) : null;
  if (start === null || end === null || start > end) return false;
  if (history.length === 1) return true;
  const entered = jsonObject(history.at(-2))?.handoff_at;
  const lower = typeof entered === "string" ? parseTodoTimestampMicros(entered) : null;
  return lower !== null && lower <= start;
}

/** A short retry must qualify before joining the numbered backoff sequence. */
function allowsPreparationRetry(
  session: JsonObject, request: JsonObject, attempt: ManagedAttemptSlot, basis: JsonObject, retry: JsonObject, stop: bigint,
): boolean {
  if (attempt.stage === "primary" || attempt.stage === "quota_retry") return true;
  if (attempt.stage !== "precommit_retry") return false;
  const slot = attempt.base_slot;
  if (basis.obligation == null && retry.error_code === "runtime_unavailable") {
    return basis.preparation_source === undefined;
  }
  const first = jsonObject(basis.preparation_source);
  if (!first || first.session_id !== retry.session_id || first.client_turn_id !== "managed." + slot
      || first.origin !== "native_loopx" || first.loopx_execution !== true || first.automatic_advancement !== true
      || retry.started_at !== null
      || !isDeepStrictEqual(first.loopx_request, {...request, turn_instance_id: "managed-session." + slot})) return false;
  const end = typeof first.completed_at === "string" ? parseTodoTimestampMicros(first.completed_at) : null;
  const next = typeof retry.created_at === "string" ? parseTodoTimestampMicros(retry.created_at) : null;
  if (end === null || next === null || end >= next || next > stop) return false;
  if (basis.obligation == null) {
    return first.started_at === null && isManagedPreDispatchFailure(first)
      && first.error_code === retry.error_code
      && (retry.error_code === "resume_failed"
        || (request.host === "codex-app-server" && retry.error_code === "model_auth_unavailable"));
  }
  // Two OAR executors can have identical requests. A handoff during or
  // after the refusal cannot authorize recovery on the receiving endpoint.
  const history = session.upstream_context_history;
  if (request.host === "oar" && history != null) {
    if (!Array.isArray(history)) return false;
    if (history.length) {
      const entered = lastExecutorHandoff(session)?.at ?? null;
      const created = typeof first.created_at === "string" ? parseTodoTimestampMicros(first.created_at) : null;
      if (entered === null || created === null || created < entered || created > end) return false;
    }
  }
  return refusedReviewStart(first, basis.journal);
}

function refusedReviewStart(prior: JsonObject, journal: unknown): boolean {
  const result = jsonObject(jsonObject(prior.response)?.native_loopx);
  const effects = jsonObject(result?.effects);
  return prior.delta_count === 0 && prior.upstream_turn_id === null && result !== null && effects !== null
    && isManagedPreHostRefusalCode(result.error_code)
    && isManagedRepeatableFailure(prior, result) && isManagedRefusedBeforeHost(result, effects, journal);
}

/** One delayed retry sequence per slot, including automatic reviews. */
function quotaRecoveryAttempt(
  session: JsonObject,
  request: JsonObject,
  basis: JsonObject,
): ManagedRetryDecision {
  const prior = jsonObject(basis.prior);
  const response = jsonObject(prior?.response);
  const result = jsonObject(response?.native_loopx);
  const effects = jsonObject(result?.effects);
  const actor = requireJsonObject(request.actor, "managed actor");
  const instance = String(request.turn_instance_id);
  const operation = instance.slice("managed-session.".length);
  if (session.continue_goal !== true || session.status !== "ready" || session.active_turn_id != null
      || request.work_kind !== "native_turn" || request.creation_request !== undefined
      || request.registered_watch !== undefined || request.idle_delegation !== undefined
      || request.held_frontier_bypass !== undefined
      || !instance.startsWith("managed-session.")
      || !prior || prior.session_id !== session.session_id || prior.client_turn_id !== "managed." + operation
      || prior.origin !== "native_loopx" || prior.loopx_execution !== true || prior.automatic_advancement !== true) {
    return {retry_allowed: false};
  }
  const sameRequest = isDeepStrictEqual(prior.loopx_request, request)
    && matchesAttemptThread(prior, session.upstream_thread_id);
  const completedMicros = typeof prior.completed_at === "string" ? parseTodoTimestampMicros(prior.completed_at) : null;
  const nowMs = typeof basis.now_ms === "number" && Number.isFinite(basis.now_ms) ? basis.now_ms : null;
  // Derive the next slot and backoff from the exact recorded attempt. A caller
  // cannot restart the exponential delay by submitting a smaller ordinal.
  if (completedMicros === null || nowMs === null) return {retry_allowed: false};
  const review = basis.obligation != null;
  const choices = request.advancement_choices !== undefined;
  const parsed = parseManagedAttemptSlot(operation, {review, choices});
  if (!parsed) return {retry_allowed: false};
  const slot = parsed.base_slot;
  const refusedReview = review && parsed.stage === "quota_retry" && refusedReviewStart(prior, basis.journal);
  const restartRecovery = isManagedRestartInterruptedTurn(prior, parsed, basis.journal);
  const transientPrehost = !review && result !== null && effects !== null
    && isManagedPreHostZeroEffectFailure(prior, result, effects, basis.journal);
  if (review) {
    if (request.material_review_page_ref !== undefined
        || (!restartRecovery && basis.pre_dispatch_recovery !== true)
        || (!refusedReview && !restartRecovery && (prior.started_at !== null || prior.error_code !== "resume_failed"))
        || !matchesReplanAttempt(prior.automatic_advancement, request, slot, basis.obligation)) {
      return {retry_allowed: false};
    }
  } else if (parsed.is_primary && !restartRecovery && !transientPrehost
      && (choices || !sameRequest || basis.pre_dispatch_recovery === true)) {
    return {retry_allowed: false};
  }
  const quotaAttempt = computeManagedQuotaAttempt(parsed);
  if (!Number.isSafeInteger(quotaAttempt)
      || (basis.quota_attempt !== undefined && basis.quota_attempt !== quotaAttempt)) return {retry_allowed: false};
  const retryOperation = nextManagedRetryOperation(parsed);
  const afterDelay = (reason: string, seconds = managedTransientBackoffSeconds(quotaAttempt)) =>
    evaluateManagedRetryDelay(completedMicros, nowMs, seconds, retryOperation, reason);
  const validTarget = review || choices
    ? request.todo_id === null
    : typeof request.todo_id === "string" && !!request.todo_id;
  if (restartRecovery) {
    // Neither a missing nor an earlier journal can clear a recorded Stop or upstream launch.
    if (!sameRequest || !validTarget || prior.interrupt_requested !== false || prior.upstream_turn_id !== null) {
      return {retry_allowed: false};
    }
    const inspection = jsonObject(basis.inspection);
    // A worker can finish externally after Chat restarts. Respect the original Turn decision.
    const restartable = basis.journal === "absent" ? basis.inspection == null : (
      basis.journal === "present" && matchesTurnJournal(inspection)
      && unstartedHost(inspection)
      && isDeepStrictEqual(inspection.effects, [])
    );
    if (!restartable) return {retry_allowed: false};
    return afterDelay(prior.error_code === "execution_worker_exited" ? prior.error_code : "server_restarted");
  }
  if (transientPrehost) {
    if (!sameRequest || !validTarget) return {retry_allowed: false};
    // An attempted selection has its own receipt and retry rules.
    if (choices && parsed.is_primary && result.error_code !== "lock_acquire_timeout"
        && (result.agent_selection !== undefined || result.effects_scope !== "current_invocation"
            || !repeatableTurnStart(result))) return {retry_allowed: false};
    return afterDelay("transient_prehost");
  }
  if (basis.pre_dispatch_recovery === true) {
    if (!sameRequest || !validTarget || basis.journal !== "absent"
        || (!refusedReview && !isManagedPreDispatchFailure(prior))) {
      return {retry_allowed: false};
    }
    return allowsPreparationRetry(session, request, parsed, basis, prior, completedMicros)
      ? afterDelay("pre_dispatch_recovery") : {retry_allowed: false};
  }
  if (prior.status !== "completed" || prior.error_code != null || prior.has_error === true
      || !result || result.ok !== false || result.schema_version !== "loopx_turn_execution_v0"
      || result.mode !== "run_once" || (result.replayed != null && result.replayed !== false)
      || !effects || effects.quota_spent !== false
      || effects.scheduler_acknowledged !== false) {
    return {retry_allowed: false};
  }
  let qualified = false;
  if (request.advancement_choices !== undefined) {
    const stale = result.error_code === "quota_canonical_source_changed";
    if (!sameRequest || request.todo_id !== null || basis.journal !== "absent"
        || !unboundSelection(prior, request, stale ? basis : {...basis, selection_event: result}, false)) {
      return {retry_allowed: false};
    }
    if (stale) return afterDelay("transient_prehost");
    if (result.error_code === "turn_todo_selection_rejected") {
      return afterDelay("selection_rejected");
    }
    qualified = result.error_code === "quota_exhausted";
  } else if (typeof request.todo_id === "string" && !!request.todo_id) {
    // A local hook can record an observation on any attempt. Only the worker
    // trace can contradict an otherwise repeatable refusal after tool use.
    qualified = basis.worker_trace_clear === true && prior.delta_count === 0
      && effects.host_invoked === true && result.replayed === false && result.agent_selection == null
      && (sameRequest || boundQuotaHandoff(session, request, prior, nowMs))
      && quotaWorkerRefusal(actor, request.todo_id, result, basis);
  }
  if (!qualified) return {retry_allowed: false};
  return afterDelay("quota_exhausted", quotaCooldownSeconds(result, quotaAttempt));
}

function requireAdvancementChoices(request: JsonObject, session: JsonObject, turn: JsonObject | null): void {
  const entries = Object.entries(requireJsonObject(request.advancement_choices, "automatic advancement revisions"));
  if (request.work_kind !== "native_turn" || (!turn && session.continue_goal !== true) || request.todo_id !== null ||
      request.creation_request !== undefined || entries.length < 2 ||
      entries.some(([id, rev]) => !/^todo_[A-Za-z0-9_-]{1,100}$/.test(id) || typeof rev !== "string" || !/^advancement\.[a-f0-9]{40}$/.test(rev))) {
    throw new EffectRuntimeRequestError("automatic choice requires original Todo revisions on an opted-in conversation");
  }
  const digest = createHash("sha256").update(entries.map(([, value]) => value).sort().join("|")).digest("hex").slice(0, 40);
  const base = `managed-session.advancement.choice.${digest}`;
  if (request.turn_instance_id !== base && !String(request.turn_instance_id).startsWith(base + ".")) {
    throw new EffectRuntimeRequestError("automatic choice belongs to a different set of Todo revisions");
  }
}

const MANAGED_ACTOR_FIELDS = ["schema_version", "goal_id", "goal_instance_id", "agent_id", "session_id", "workspace_path"];
const MANAGED_BASE_FIELDS = ["operation", "host", "actor", "turn_instance_id", "todo_id", "validation_command", "work_kind"];
const OWNER_INSTRUCTION_FIELDS = [...MANAGED_BASE_FIELDS, "executor_id", "permission_mode"];
const GOAL_INSTANCE_ID_RE = /^[A-Za-z0-9._-]{1,160}$/;
const MANAGED_AGENT_ID_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$/;
const HEX_ID_32_RE = /^[a-f0-9]{32}$/;
const MANAGED_SESSION_INSTANCE_RE = /^managed-session\.[A-Za-z0-9._:-]{1,120}$/;

function isValidManagedActor(
  actor: JsonObject,
  goalId: unknown,
  goalInstanceId: unknown,
  sessionId: unknown,
  delivery: unknown,
): boolean {
  return !Object.keys(actor).some(key => !MANAGED_ACTOR_FIELDS.includes(key))
    && actor.schema_version === "loopx_managed_session_actor_v0"
    && actor.goal_id === goalId
    && actor.goal_instance_id === goalInstanceId
    && actor.workspace_path === delivery
    && actor.session_id === sessionId
    && typeof actor.agent_id === "string" && MANAGED_AGENT_ID_RE.test(actor.agent_id)
    && typeof actor.session_id === "string" && HEX_ID_32_RE.test(actor.session_id);
}

function managedPermission(session: JsonObject, host: string) {
  if (host === "oar") return "unrestricted_explicit";
  return session.managed_permission_mode === undefined ? "workspace_write" : session.managed_permission_mode;
}

function requireManagedPermission(session: JsonObject, host: string) {
  const mode = managedPermission(session, host);
  if (!codexTaskPermission(mode)) throw new EffectRuntimeRequestError("unknown managed permission");
  return mode;
}

function validateManagedOwnerInstructionRequest(
  session: JsonObject,
  request: JsonObject,
  expectedHost: string,
  delivery: unknown,
): {mode: string; instance: string; delivery: string} | null {
  const mode = managedPermission(session, expectedHost);
  const instance = request.turn_instance_id;
  const paths = typeof delivery === "string" && posix.isAbsolute(delivery) ? posix : win32;
  if (request.operation !== "native_turn" || request.work_kind !== "owner_instruction"
      || request.host !== expectedHost || request.executor_id !== session.agent_id
      || request.permission_mode !== mode || (mode !== "workspace_write" && mode !== "unrestricted_explicit")
      || request.todo_id !== null || request.validation_command !== null
      || Object.keys(request).some(key => !OWNER_INSTRUCTION_FIELDS.includes(key))
      || typeof instance !== "string" || !MANAGED_SESSION_INSTANCE_RE.test(instance)
      || session.upstream_mode !== (expectedHost === "oar" ? "default" : "chat")
      || session.loopx_tools === true || jsonObject(session.loopx_mode)?.enabled === true
      || typeof delivery !== "string" || !paths.isAbsolute(delivery)
      || paths.resolve(delivery) !== delivery || delivery === paths.parse(delivery).root) {
    return null;
  }
  return {mode, instance, delivery};
}

function isValidManagedOwnerInstructionTurnBinding(
  session: JsonObject,
  turn: JsonObject,
  request: JsonObject,
  instance: string,
): boolean {
  return turn.origin === "web"
    && turn.session_id === session.session_id
    && turn.loopx_execution === true
    && turn.client_turn_id === "managed.input." + instance.slice("managed-session.".length)
    && turn.collaboration_request === undefined
    && JSON.stringify(turn.loopx_request) === JSON.stringify(request);
}

/** Shared canonical binding check for steering a queued managed owner_instruction. */
export function isManagedOwnerInstructionSteeringAllowed(session: JsonObject, turn: JsonObject): boolean {
  const expectedHost = managedSessionHostForSession(session);
  if (expectedHost === null) return false;
  if (resolveConversationScope(session).kind !== "owner_goal"
      || session.project_context != null || session.steward_context != null
      || session.session_mode !== "managed_runtime" || session.upstream_mode === "goal"
      || session.status === "closed") {
    return false;
  }
  if (typeof session.goal_id !== "string" || typeof session.managed_agent_id !== "string"
      || (session.goal_instance_id != null && (typeof session.goal_instance_id !== "string"
        || !GOAL_INSTANCE_ID_RE.test(session.goal_instance_id)))) {
    return false;
  }
  let identity: JsonObject;
  try {
    identity = goalAgentConversationIdentity({
      goal_id: session.goal_id,
      managed_agent_id: session.managed_agent_id,
    });
  } catch {
    return false;
  }
  if (session.channel_id !== identity.channel_id || session.managed_agent_id !== identity.managed_agent_id) {
    return false;
  }
  const workspace = session.managed_workspace_path;
  if (typeof workspace !== "string" || !workspace) return false;
  const checkout = session.managed_worktree;
  if (checkout !== undefined && (typeof checkout !== "string" || checkout === workspace
      || !(posix.isAbsolute(checkout) || win32.isAbsolute(checkout)))) {
    return false;
  }
  const delivery = checkout ?? workspace;
  const request = jsonObject(turn.loopx_request);
  const actor = jsonObject(request?.actor);
  if (!request || !actor) return false;
  if (!isValidManagedActor(actor, session.goal_id, session.goal_instance_id ?? null, session.session_id, delivery)
      || actor.agent_id !== session.managed_agent_id) {
    return false;
  }
  const validated = validateManagedOwnerInstructionRequest(session, request, expectedHost, delivery);
  if (validated === null) return false;
  return isValidManagedOwnerInstructionTurnBinding(session, turn, request, validated.instance);
}

/** Local owner Sessions reuse the same governed Turn host. Registration is a
 * selection, not a grant: the native Turn owner still admits the actual work.
 * A bound steward keeps its stricter provider/source admission below.
 */
export function admitManagedSessionTurn(params: JsonObject): JsonObject {
  const session = requireJsonObject(params.session, "managed Session");
  const goal = requireJsonObject(params.goal, "original Goal");
  const request = requireJsonObject(params.request, "native Turn request");
  const actor = requireJsonObject(request.actor, "managed Session actor");
  const turn = params.turn == null ? null : requireJsonObject(params.turn, "current Chat Turn");
  admitManagedSessionIdentity({...params, managed_agent_id: actor.agent_id, workspace_path: goal.workspace_path});
  const expectedHost = managedSessionHostForSession(session);
  if (expectedHost === null) {
    throw new EffectRuntimeRequestError("the original managed Agent Session identity is unavailable");
  }
  // A linked Git checkout changes the delivery directory only. Registration,
  // lifetime and owner scope remain tied to the original Goal above.
  const checkout = session.managed_worktree;
  const restoring = params.missing_worktree !== undefined;
  const absent = params.absent_checkout !== undefined;
  if ((restoring ? params.missing_worktree : absent ? params.absent_checkout : params.observed_worktree) !== checkout ||
      (checkout !== undefined && (typeof checkout !== "string" || checkout === goal.workspace_path
        || !(posix.isAbsolute(checkout) || win32.isAbsolute(checkout))))) {
    throw new EffectRuntimeRequestError("the original managed worktree is unavailable");
  }
  const returning = params.returned_workspace_contract !== undefined;
  if (returning && (!absent || !turn || turn.status !== "running" || turn.origin !== "native_loopx")) {
    throw new EffectRuntimeRequestError("only an active native Turn may return a workspace-independent result");
  }
  if (absent) {
    const contracts = returning ? [params.workspace_contract, params.returned_workspace_contract] : [params.workspace_contract];
    const preview = !turn && request.turn_instance_id === "managed-session.preview" && request.todo_id === null;
    const independent = typeof request.todo_id === "string" && session.continue_goal === true
      && contracts.every(value => {
        const contract = jsonObject(value);
        return contract?.todo_id === request.todo_id && contract?.requirement === "not_required";
      });
    if (restoring || params.observed_worktree !== undefined || !hasWorktreeRegistration(session)
        || request.work_kind !== "native_turn" || request.advancement_choices !== undefined
        || request.creation_request !== undefined || !(preview || independent)) {
      throw new EffectRuntimeRequestError("this task requires its original managed worktree");
    }
  }
  // A return retains the original actor. The project fallback only applies
  // when starting independent work after the checkout disappeared.
  const delivery = absent && !(returning && actor.workspace_path === checkout)
    ? goal.workspace_path : checkout ?? goal.workspace_path;
  const fields = MANAGED_ACTOR_FIELDS;
  if (!isValidManagedActor(actor, goal.goal_id, goal.goal_instance_id, session.session_id, delivery)) {
    throw new EffectRuntimeRequestError("the native Turn must retain its original managed Session and Goal lifetime");
  }
  const baseFields = MANAGED_BASE_FIELDS;
  if (request.work_kind === "owner_instruction") {
    // A local operator can direct the active Loop. This grants no scheduler,
    // Todo, validation, delegation, or settlement authority.
    const validated = validateManagedOwnerInstructionRequest(session, request, expectedHost, delivery);
    if (validated === null || restoring
        || (turn && (!isValidManagedOwnerInstructionTurnBinding(session, turn, request, validated.instance)
          || turn.turn_id !== session.active_turn_id || !["starting", "running"].includes(String(turn.status))))) {
      throw new EffectRuntimeRequestError("the original managed instruction or its permission is no longer current");
    }
    const {mode, delivery: normalizedDelivery} = validated;
    const policy = expectedHost === "oar" ? {type: mode, permissionMode: mode, workspacePath: normalizedDelivery,
      sandboxEnforced: false, readOnlyEnforced: false} : codexWritePolicy(normalizedDelivery, mode === "unrestricted_explicit", false);
    // The owner request stays bound to the active member, outside Task selection.
    return {actor, workspace_path: normalizedDelivery, instruction_policy: policy, defer_manager_status: true};
  }
  const observationOnly = request.work_kind === "monitor";
  const reportWork = request.work_kind === "report";
  const scheduledWork = request.work_kind === "scheduled_task";
  const requestFields = [...baseFields,
    ...(request.creation_request === undefined ? [] : ["creation_request"]),
    ...(request.advancement_choices === undefined ? [] : ["advancement_choices"]),
    ...(request.idle_delegation === undefined ? [] : ["idle_delegation"]),
    ...(request.held_frontier_bypass === undefined ? [] : ["held_frontier_bypass"]),
    ...(request.material_review_page_ref === undefined ? [] : ["material_review_page_ref"]),
    ...(request.registered_watch === undefined ? [] : ["registered_watch"]),
    ...(observationOnly ? ["monitor_deadline", "monitor_lease_version", "monitor_restart_recovery"] : []),
    ...(reportWork ? ["report_window_id", "report_subscription_revision", "report_quota_recovery", "report_timeout_recovery"] : []),
    ...(scheduledWork ? ["schedule_window_id", "schedule_subscription_revision"] : [])];
  if (Object.keys(request).some(key => !requestFields.includes(key))
      || request.operation !== "native_turn" || request.host !== expectedHost || !["native_turn", "monitor", "report", "scheduled_task"].includes(String(request.work_kind))
      || request.validation_command !== null
      || typeof request.turn_instance_id !== "string" || !/^[A-Za-z0-9._:-]{1,160}$/.test(request.turn_instance_id)
      || request.todo_id !== null && (typeof request.todo_id !== "string" || !/^todo_[A-Za-z0-9_-]{1,100}$/.test(request.todo_id))) {
    throw new EffectRuntimeRequestError("managed work uses the native task's existing validation, without caller commands");
  }
  if (params.preflight_observation !== undefined) {
    const basis = requireJsonObject(params.preflight_observation, "original handoff preflight");
    return {unstarted: !turn && !restoring && !absent && Object.keys(request).every(key => baseFields.includes(key))
      && unstartedHandoffReview(session, request, basis)};
  }
  if (request.advancement_choices !== undefined) requireAdvancementChoices(request, session, turn);
  const page = request.material_review_page_ref;
  const idleReviewCount = Number(page !== undefined)
    + Number(request.idle_delegation !== undefined)
    + Number(request.held_frontier_bypass !== undefined);
  if (idleReviewCount > 0) {
    if (request.work_kind !== "native_turn" || request.todo_id !== null || request.advancement_choices !== undefined ||
      request.creation_request !== undefined || request.registered_watch !== undefined || session.continue_goal !== true ||
      (turn && turn._automatic_continuation !== true) || idleReviewCount > 1) {
      throw new EffectRuntimeRequestError("idle review requires one automatic review source and no task");
    }
  }
  if (page !== undefined && (typeof page !== "string" || !ENVELOPED_SHA256_PATTERN.test(page))) {
    throw new EffectRuntimeRequestError("inbox review requires the original page");
  }
  const delegation = request.idle_delegation !== undefined;
  if (delegation || request.held_frontier_bypass !== undefined) {
    const proof = requireJsonObject(delegation ? request.idle_delegation : request.held_frontier_bypass, "held review");
    if (!/^managed-session\.replan\.[a-f0-9]{40}(?:\.|$)/.test(request.turn_instance_id) ||
      Object.keys(proof).length !== (delegation ? 2 : 1) || typeof proof.held_advancement_digest !== "string" ||
      !BARE_SHA256_PATTERN.test(proof.held_advancement_digest) ||
      (delegation && !readDelegationReviewFrontierRevision("unlinked_incoming_delegation", proof.frontier_revision))) {
      throw new EffectRuntimeRequestError(delegation ? "idle review requires the original automatic delegation revision"
        : "held frontier bypass requires the original held advancement digest");
    }
  }
  if (request.registered_watch !== undefined) {
    const source = requireJsonObject(params.registered_watch, "current watch source");
    const watch = requireJsonObject(request.registered_watch, "original watch source");
    if (request.work_kind !== "native_turn"
        || expectedHost !== "codex-app-server"
        || actor.agent_id === "steward"
        || request.creation_request !== undefined || request.advancement_choices !== undefined
        || !request.todo_id || source.todo_id !== request.todo_id || (!turn && session.continue_goal !== true)
        || Object.keys(source).length !== Object.keys(watch).length
        || Object.keys(source).some(key => watch[key] !== source[key])) {
      throw new EffectRuntimeRequestError("the original managed watch or deadline changed");
    }
  }
  if (request.creation_request !== undefined) {
    const original = projectGoalCreationExecutionRequest({proposal: params.creation_proposal,
      session, goal, current_original_task: params.current_original_task});
    const retained = requireJsonObject(request.creation_request, "original creation execution request");
    if (request.work_kind !== "native_turn" || original === null
        || Object.keys(retained).length !== Object.keys(original).length
        || Object.entries(original).some(([key, value]) => JSON.stringify(retained[key]) !== JSON.stringify(value))
        || request.todo_id !== original.todo_id
        || request.turn_instance_id !== `managed-session.${original.operation_id}`) {
      throw new EffectRuntimeRequestError("native execution must retain its exact confirmed original creation request");
    }
  }
  if (observationOnly) {
    const monitor = requireJsonObject(params.monitor_todo, "original managed Session monitor");
    if (monitor.target_key !== `managed-session-watch.${session.session_id}`
        || monitor.task_class !== "continuous_monitor" || monitor.action_kind !== "local_runtime_observe"
        || monitor.claimed_by !== actor.agent_id || ![true, "true"].includes(monitor.watch_only as boolean | string)
        || monitor.status !== "open" || monitor.todo_id !== request.todo_id
        || typeof request.monitor_deadline !== "string" || request.monitor_deadline !== monitor.next_due_at
        || !Number.isSafeInteger(request.monitor_lease_version) || Number(request.monitor_lease_version) < 0) {
      throw new EffectRuntimeRequestError("a local watch must retain its original Agent, Session, Todo and deadline");
    }
  }
  admitMonitorRestartRecovery(params, request, session);
  if (reportWork) {
    const window = requireJsonObject(params.report_window, "original report window");
    const subscription = requireJsonObject(params.report_subscription, "current report subscription");
    const todo = requireJsonObject(params.report_todo, "original report Todo");
    const recovery = params.report_settlement_recovery == null ? null
      : requireJsonObject(params.report_settlement_recovery, "native original report recovery");
    const settlementOnly = reportSettlementOnly(params, request, todo);
    if (subscription.enabled !== true || subscription.profile_preset !== "weekly-progress"
        || subscription.route_ref !== `managed-session:${session.session_id}`
        || subscription.effective_revision !== request.report_subscription_revision
        || window.subscription_revision !== request.report_subscription_revision
        || window.window_id !== request.report_window_id || window.goal_id !== actor.goal_id
        || window.agent_id !== actor.agent_id || todo.todo_id !== request.todo_id
        || todo.target_key !== window.window_id || todo.claimed_by !== actor.agent_id
        || todo.action_kind !== "generate_periodic_report" || !(todo.status === "open" && !recovery || settlementOnly)) {
      throw new EffectRuntimeRequestError("report execution requires the original Session subscription, window and task");
    }
  } else if (params.report_settlement_recovery != null || params.report_frozen_contract_recovery != null) {
    throw new EffectRuntimeRequestError("report recovery belongs only to its original calendar report");
  }
  if (scheduledWork) {
    const basis = requireJsonObject(params.scheduled_task, "original scheduled task");
    const subscription = requireJsonObject(basis.subscription, "current task subscription");
    const window = requireJsonObject(basis.window, "original calendar window");
    const todo = requireJsonObject(basis.todo, "original finite task");
    const frozen = requireJsonObject(basis.definition, "original task definition");
    const originalActor = requireJsonObject(frozen.actor, "original task actor");
    const task = requireJsonObject(subscription.task, "configured task");
    const frozenTask = requireJsonObject(frozen.task, "frozen task");
    const sourceTask = requireJsonObject(basis.source_task, "current completed source Task");
    const originalSource = requireJsonObject(frozen.source_task, "original source Task");
    const inherited = ["action_kind", "task_domain", "task_repository", "capability_binding_ref", "priority",
      "required_write_scopes", "required_capabilities", "target_capabilities", "required_decision_scopes", "excluded_agents"];
    const originalFields = [...inherited, "todo_id", "text", "claimed_by", "status", "task_class",
      "completion_validation_sha256", "completion_validation_revision", "completion_turn_key"];
    if (subscription.enabled !== true || subscription.source !== "goal_override"
        || subscription.profile_preset !== "session-task" || subscription.route_ref !== `managed-session:${session.session_id}`
        || subscription.effective_revision !== request.schedule_subscription_revision
        || window.subscription_revision !== request.schedule_subscription_revision
        || window.window_id !== request.schedule_window_id || window.goal_id !== actor.goal_id || window.agent_id !== actor.agent_id
        || fields.some(key => originalActor[key] !== actor[key])
        || frozenTask.source_todo_id !== task.source_todo_id || task.source_todo_id !== sourceTask.todo_id
        || originalFields.some(key => JSON.stringify(sourceTask[key] ?? null) !== JSON.stringify(originalSource[key] ?? null))
        || sourceTask.claimed_by !== actor.agent_id || sourceTask.status !== "done"
        || sourceTask.task_class !== "advancement_task" || sourceTask.completion_validation_required !== true
        || sourceTask.action_kind === "generate_periodic_report" || /^cadence_[a-f0-9]{64}$/.test(String(sourceTask.target_key ?? ""))
        || todo.todo_id !== request.todo_id || todo.target_key !== window.window_id
        || todo.claimed_by !== actor.agent_id || todo.task_class !== "advancement_task"
        || todo.status !== "open" || todo.text !== frozen.todo_text
        || ["action_kind", "task_domain", "task_repository", "capability_binding_ref", "priority"].some(key => todo[key] !== sourceTask[key])
        || ["required_write_scopes", "required_capabilities", "target_capabilities", "required_decision_scopes", "excluded_agents"]
          .some(key => JSON.stringify(todo[key] ?? []) !== JSON.stringify(sourceTask[key] ?? []))
        || todo.completion_validation_required !== true) {
      throw new EffectRuntimeRequestError("scheduled work requires its original explicit task, validation, Session and calendar window");
    }
  }
  const creation = jsonObject(request.creation_request);
  const queued = turn !== null && turn.status === "queued"
    && turn.started_at === null && turn.upstream_turn_id === null && turn.delta_count === 0
    && !Object.hasOwn(turn, "_acceptance")
    && (creation !== null ? turn.client_turn_id === `managed.${creation.operation_id}`
      : typeof params.resume_queued_turn_id === "string" && params.resume_queued_turn_id === turn.turn_id
        && queuedAutomaticBinding(session, turn, request));
  const activeInboxMention = turn !== null
    && session.continue_goal === true
    && !restoring
    && request.work_kind === "native_turn"
    && request.turn_instance_id === "managed-session.inbox-steer"
    && request.todo_id == null
    && creation === null
    && params.progress_settlement === undefined
    && params.continuation_retry === undefined
    && params.workspace_repair === undefined
    && turn.session_id === session.session_id
    && turn.turn_id === session.active_turn_id
    && turn.status === "running"
    && turn.origin === "lark"
    && turn.loopx_execution !== true
    && turn.loopx_request == null
    && typeof turn.client_turn_id === "string"
    && turn.client_turn_id.startsWith("inbox.")
    && BARE_SHA256_PATTERN.test(turn.client_turn_id.slice("inbox.".length));
  if (turn ? (!activeInboxMention && (turn.session_id !== session.session_id || turn.turn_id !== session.active_turn_id
      || !(["starting", "running"].includes(String(turn.status)) || queued) || turn.origin !== "native_loopx"
      || turn.loopx_execution !== true || JSON.stringify(turn.loopx_request) !== JSON.stringify(request)))
    : session.active_turn_id || params.queued_turn_count !== 0) {
    throw new EffectRuntimeRequestError("the original conversation is busy or no longer owns this Turn; retain its current work");
  }
  if (restoring) {
    if (turn !== null || session.continue_goal !== true || params.observed_worktree !== undefined
        || request.work_kind !== "native_turn" || request.turn_instance_id !== "managed-session.preview"
        || request.todo_id != null || creation || params.workspace_repair !== undefined
        || !hasWorktreeRegistration(session)) {
      throw new EffectRuntimeRequestError("only an idle enrolled Session may restore its original worktree");
    }
    return {restore_worktree: true};
  }
  admitReportSelectionRecovery(params, request, session.session_id);
  admitReportQuotaRecovery(params, request, session);
  admitReportTimeoutRecovery(params, request, session);
  if (returning) return {result_only: true};
  if (params.progress_settlement !== undefined) {
    const resolution = !turn && params.workspace_repair === undefined && params.continuation_retry === undefined
      ? recoverableProgress(session, request, actor, requireJsonObject(params.progress_settlement, "managed progress"))
      : null;
    if (resolution?.validate_progress && requireManagedPermission(session, expectedHost) === "read_only") {
      return {resume_progress: false};
    }
    return {resume_progress: resolution !== null, ...resolution};
  }
  if (params.continuation_retry !== undefined) {
    const retry = requireJsonObject(params.continuation_retry, "prior attempt");
    if (retry.quota_recovery === true) {
      if (turn || params.workspace_repair !== undefined) return {retry_allowed: false};
      return quotaRecoveryAttempt(session, request, retry);
    }
    return {retry_allowed: !turn && params.workspace_repair === undefined
      && retryBeforeStart(session, request, retry)};
  }
  if (params.workspace_repair !== undefined) {
    if (turn !== null || observationOnly || reportWork || scheduledWork || request.todo_id != null
        || session.managed_worktree !== undefined || session.active_turn_id != null || params.queued_turn_count !== 0) {
      throw new EffectRuntimeRequestError("the managed Goal cannot prepare this delivery worktree");
    }
    requireDeliveryWorktree(params, actor.agent_id);
    return {actor, workspace_path: delivery, prepare_worktree: true};
  }
  return {actor, workspace_path: delivery, goal_workspace_path: goal.workspace_path,
    host: expectedHost, observation_only: observationOnly,
    // Managed work consumes the checked Core envelope. Other work kinds
    // retain their existing evidence contracts, including observation.
    defer_manager_status: request.work_kind === "native_turn",
    ...(request.work_kind === "native_turn" ? {session_permission_mode: requireManagedPermission(session, expectedHost)} : {}),
    ...(jsonObject(request.creation_request)?.permission === "read_only" ? {creation_read_only: true} : {})};
}

/** Both original conversation hosts use the native journal's no-model recovery. */

export function observeManagedWork(params: JsonObject): JsonObject {
  const goal = requireJsonObject(params.goal, "original Goal");
  const actor = requireJsonObject(params.actor, "original managed Agent");
  if (goal.goal_id !== actor.goal_id || goal.goal_instance_id !== actor.goal_instance_id || !Array.isArray(params.todos)) {
    throw new EffectRuntimeRequestError("the complete original Goal work source is unavailable");
  }
  const tasks = params.todos.map(value => requireJsonObject(value, "native Todo"))
    .filter(row => row.task_class !== "continuous_monitor")
    .sort((a, b) => String(a.todo_id).localeCompare(String(b.todo_id)))
    .map(row => Object.fromEntries(["todo_id", "status", "priority", "task_class", "action_kind", "claimed_by",
      "title", "note", "evidence", "reason", "completion_receipt_id"].map(key => [key, row[key] ?? null])));
  return {...monitorObservation({goal_id: goal.goal_id, goal_instance_id: goal.goal_instance_id, tasks}, params.previous_hash),
    observed_task_count: tasks.length, own_monitor_bookkeeping_excluded: true};
}


export function canonicalNativeTaskSandboxPolicy(params: JsonObject): JsonObject {
  const mode = params.session_permission_mode === undefined ? "workspace_write" : params.session_permission_mode;
  if (!codexTaskPermission(mode)) throw new EffectRuntimeRequestError("unknown managed permission");
  const actor = requireJsonObject(params.actor, "original native Task actor");
  const authority = requireJsonObject(params.authority, "admitted Task authority");
  const identity = requireJsonObject(authority._work_identity, "checked original work identity");
  if ((params.host !== "codex-app-server" && params.host !== "oar")
      || actor.schema_version !== "loopx_managed_session_actor_v0"
      || typeof actor.workspace_path !== "string" || !actor.workspace_path
      || identity.goal_id !== actor.goal_id || identity.agent_id !== actor.agent_id || authority.should_run !== true) {
    throw new EffectRuntimeRequestError("native host policy requires the original admitted member");
  }
  // A review has its own Turn authority. It cannot borrow or complete a Task.
  const review = identity.todo_id === "";
  if (review) {
    const packet = requireJsonObject(authority.replan_action_packet, "admitted review");
    if (packet.schema_version !== "replan_action_packet_v0" || packet.decision !== "replan_required"
        || ![actor.goal_id, actor.agent_id, packet.obligation_id].every(id => typeof id === "string" && id.trim())
        || authority.normal_delivery_allowed !== false || authority.execution_preparation != null
        || params.validation !== undefined || params.task_lease !== undefined || params.registered_watch !== undefined
        || params.session_permission_mode === undefined) {
      throw new EffectRuntimeRequestError("native review requires its own admitted obligation and current permission");
    }
  } else {
    const validation = requireJsonObject(params.validation, "current Task validation plan");
    const preparation = requireJsonObject(authority.execution_preparation, "original Task execution preparation");
    const undeclaredTask = validation.state === "unbound" && validation.reason === "no_declaration"
      && validation.source === null && validation.canonical_done === false
      && Array.isArray(validation.effects) && validation.effects.length === 0;
    if (identity.todo_id !== validation.todo_id || preparation.todo_id !== validation.todo_id
        || preparation.agent_id !== actor.agent_id || preparation.state !== "ready" || preparation.delivery_allowed !== true
        || authority.normal_delivery_allowed !== true || (validation.state !== "ready" && !undeclaredTask)) {
      throw new EffectRuntimeRequestError("native host policy requires the original admitted Task, validation and execution lease");
    }
  }
  const readonly = {type: "readOnly", networkAccess: false};
  const codex = params.host === "codex-app-server";
  if (params.registered_watch !== undefined) {
    if (!codex || requireJsonObject(params.registered_watch, "original watch").todo_id !== identity.todo_id) {
      throw new EffectRuntimeRequestError("the managed watch no longer owns this observation");
    }
    return readonly;
  }
  if (params.host === "oar"
      && (typeof params.oar_runtime_id !== "string" || !OAR_MANAGED_RUNTIME_IDS.has(params.oar_runtime_id))) {
    throw new EffectRuntimeRequestError(
      "native OAR host policy requires an authorized unrestricted_explicit runtime (antigravity, claude, pi, or opencode)",
    );
  }

  if (codex && (params.creation_read_only === true || mode === "read_only")) return readonly;

  if (!review) {
    const lease = requireJsonObject(params.task_lease, "current original Task write lease");
    if (lease.schema_version !== "task_lease_v0" || lease.status !== "active"
        || lease.goal_id !== actor.goal_id || lease.todo_id !== identity.todo_id || lease.owner !== actor.agent_id
        || !Number.isSafeInteger(lease.version) || Number(lease.version) < 1
        || !Array.isArray(lease.write_scopes)) {
      throw new EffectRuntimeRequestError("native Task writes require the same current execution lease");
    }
  }
  const paths = actor.workspace_path.startsWith("/") ? posix : win32;
  if (!paths.isAbsolute(actor.workspace_path)) {
    throw new EffectRuntimeRequestError("native filesystem policy requires the original absolute workspace");
  }
  const workspace = paths.resolve(actor.workspace_path);
  if (!codex) {
    if (review && (mode !== "unrestricted_explicit" || params.creation_read_only === true)) {
      throw new EffectRuntimeRequestError("OAR cannot enforce a restricted review");
    }
    return {type: "unrestricted_explicit", permissionMode: "unrestricted_explicit",
      oarRuntimeId: params.oar_runtime_id, sandboxEnforced: false, readOnlyEnforced: false,
      workspacePath: workspace, admittedWriteScope: "workspace_write"};
  }
  if (paths.parse(workspace).root === workspace) {
    throw new EffectRuntimeRequestError("a filesystem root is not a task checkout");
  }
  // Only a current host observation can lift the offline default of older
  // transports. Never derive permissions from the prompt or remembered capabilities.
  const selected = jsonObject(authority.selected_todo);
  const networkAccess = params.host_network_disabled === false
    && (review ? mode === "unrestricted_explicit" :
      [actor.goal_id, actor.agent_id, identity.todo_id].every(id => typeof id === "string" && id.trim().length > 0)
      && selected?.task_class === "advancement_task" && selected.todo_id === identity.todo_id
      && selected.agent_id === actor.agent_id && selected.claimed_by === actor.agent_id);
  if (mode === "unrestricted_explicit") {
    // Full Access also grants network. Require a live host observation on both paths.
    if (!networkAccess) throw new EffectRuntimeRequestError("full access requires a network-eligible Turn");
  }
  return codexWritePolicy(workspace, mode === "unrestricted_explicit", networkAccess);
}

function codexWritePolicy(workspace: string, fullAccess: boolean, networkAccess: boolean): JsonObject {
  if (fullAccess) return {type: "dangerFullAccess"};
  return {type: "workspaceWrite", writableRoots: [workspace], networkAccess,
    excludeTmpdirEnvVar: true, excludeSlashTmp: true};
}
