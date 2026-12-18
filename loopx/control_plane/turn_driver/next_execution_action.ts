/**
 * Canonical TypeScript Core owner for the next legal execution action.
 *
 * Native heartbeat / Turn CLI entrypoints and managed session adapters consume
 * this single decision reducer over shared Quota, Turn journal, task lease,
 * settlement receipt, and host execution capability facts. It never launches a
 * host, acquires or clears a lease, writes state, or spends quota.
 */
import { createHash } from "node:crypto";
import { isDeepStrictEqual } from "node:util";
import { BARE_SHA256_PATTERN, ENVELOPED_SHA256_PATTERN } from "../content_digest.ts";
import { settlementIdentity, settlementIdentityFromPlan } from "../effect_program.ts";
import {
  getHostCapabilities,
  type HostIntegrationTier,
} from "../hosts/host_harness_capabilities.ts";
import { EffectiveAction } from "../quota/effective_action.generated.ts";
import {
  buildTurnEnvelope,
  COMPLETE_TURN_DECISION_VERSION,
  completePlanningFacts,
  TURN_ENVELOPE_SCHEMA_VERSION,
  turnEnvelopeRoute,
} from "../quota/turn_envelope.ts";
import { jsonObject, requireJsonObject, type JsonObject } from "../runtime_decode.ts";
import { parseIsoTimestamp, parseTodoTimestampMicros } from "../runtime_timestamp.ts";
import type { LoopXTurnRouteValue } from "./turn_contract_generated.ts";
import { interpretTurnJournal } from "./turn_journal.ts";
import {
  awaitingScheduler,
  interruptedSchedulerRead,
  matchesOriginalTask,
  preparedSpend,
  preparedWriteback,
  reachedSpend,
  unresolvedHostStart,
} from "./turn_journal_effect_readback.ts";

export const NEXT_EXECUTION_ACTION_SCHEMA_VERSION =
  "loopx_next_execution_action_v0" as const;
export const HOST_EXECUTION_CAPABILITIES_SCHEMA_VERSION =
  "loopx_host_execution_capabilities_v0" as const;

export const NEXT_EXECUTION_ACTIONS = [
  "resume_original_turn",
  "wait_for_active_lease",
  "retry_original_settlement",
  "replan_on_changed_basis",
  "capability_action_required",
  "admit_new_turn",
  "hold_unknown_effects",
  "hold_boundary",
] as const;
export type NextExecutionActionKind = (typeof NEXT_EXECUTION_ACTIONS)[number];

export const NEXT_EXECUTION_BOUNDARY_KINDS = [
  "budget",
  "cadence_interval",
  "generation",
  "stop",
  "workspace",
  "replan_basis_unchanged",
  "retry_exhausted",
  "not_runnable",
] as const;
export type NextExecutionBoundaryKind =
  (typeof NEXT_EXECUTION_BOUNDARY_KINDS)[number];

export const OAR_MANAGED_AGENT_ENDPOINTS: ReadonlySet<string> = new Set([
  "agy-cli",
  "pi",
  "opencode",
]);
export const OAR_MANAGED_RUNTIME_IDS: ReadonlySet<string> = new Set([
  "antigravity",
  "pi",
  "opencode",
]);

export interface HostExecutionCapabilities extends JsonObject {
  schema_version: typeof HOST_EXECUTION_CAPABILITIES_SCHEMA_VERSION;
  host_id: string;
  executor_id: string | null;
  integration_tier: HostIntegrationTier;
  supports_idle_thread_non_execution_proof: boolean;
  supports_native_account_auth_retry: boolean;
  supports_registered_watch_lane: boolean;
  supports_executor_handoff: boolean;
  supports_directory_bound_opening_worktree: boolean;
  supports_settlement_only_resume: boolean;
}

export interface ReplanFollowupEvaluator {
  (params: JsonObject): {
    eligible: boolean;
    followups: JsonObject[];
    basis_unchanged: boolean;
    unverified_effects: boolean;
  };
}

export function managedEndpointForExecutor(agent: unknown): {
  readonly host: "codex-app-server" | "oar";
  readonly adapter: "codex_app_server" | "oar_runtime";
} | null {
  if (agent === "codex") {
    return { host: "codex-app-server", adapter: "codex_app_server" } as const;
  }
  if (typeof agent === "string" && OAR_MANAGED_AGENT_ENDPOINTS.has(agent)) {
    return { host: "oar", adapter: "oar_runtime" } as const;
  }
  return null;
}

export function resolveHostExecutionCapabilities(params: {
  host?: unknown;
  executor_id?: unknown;
}): HostExecutionCapabilities {
  const rawExecutor =
    typeof params.executor_id === "string" && params.executor_id.trim().length > 0
      ? params.executor_id.trim()
      : null;
  const endpoint = rawExecutor !== null ? managedEndpointForExecutor(rawExecutor) : null;
  const rawHost =
    typeof params.host === "string" && params.host.trim().length > 0
      ? params.host.trim()
      : endpoint?.host ?? "generic-cli";
  const descriptor = /^[a-z][a-z0-9_-]{0,63}$/.test(rawHost)
    ? getHostCapabilities(rawHost)
    : null;
  const hostId = descriptor?.host_id ?? rawHost;
  const tier: HostIntegrationTier = descriptor?.integration_tier ?? "boundary_cli";
  const hasManagedThreadResume =
    descriptor?.supported_capabilities.includes("managed_thread_resume") ?? false;
  const supportsIdleThreadProof =
    hostId === "codex-app-server" &&
    tier === "orchestrated_app" &&
    hasManagedThreadResume;
  const supportsDirectoryBoundOpeningWorktree =
    hostId === "oar" &&
    (rawExecutor === null ||
      OAR_MANAGED_AGENT_ENDPOINTS.has(rawExecutor) ||
      OAR_MANAGED_RUNTIME_IDS.has(rawExecutor));
  return {
    schema_version: HOST_EXECUTION_CAPABILITIES_SCHEMA_VERSION,
    host_id: hostId,
    executor_id: rawExecutor,
    integration_tier: tier,
    supports_idle_thread_non_execution_proof: supportsIdleThreadProof,
    supports_native_account_auth_retry: hostId === "codex-app-server",
    supports_registered_watch_lane: hostId === "codex-app-server",
    supports_executor_handoff:
      hostId === "codex-app-server" || hostId === "oar",
    supports_directory_bound_opening_worktree: supportsDirectoryBoundOpeningWorktree,
    supports_settlement_only_resume: true,
  };
}

function observedTime(value: unknown): Date | null {
  return typeof value === "string" ? parseIsoTimestamp(value) : null;
}

function rejectedSpend(failure: JsonObject, original: JsonObject): boolean {
  const decision = jsonObject(original.recovery_decision);
  return (
    failure.status === "failed" &&
    failure.result_kind === "quota_spend_failed" &&
    original.journal_status === "failed" &&
    reachedSpend(original) &&
    decision?.action === "return_existing" &&
    decision.can_continue === false &&
    decision.reason === "failed_retry_not_requested" &&
    jsonObject(original.recorded_effects)?.quota_spent === false
  );
}

/** A later reply is a boundary unless its receipt proves another binding.
 * Candidate membership is not selection. A replan is bound to its obligation. */
function independentReplies(
  later: unknown,
  prior: JsonObject,
  actor: JsonObject,
  request: JsonObject,
): boolean {
  if (
    !Array.isArray(later) ||
    !later.length ||
    later.length >= 64 ||
    prior._automatic_continuation !== true ||
    typeof request.todo_id !== "string" ||
    !request.todo_id ||
    request.advancement_choices !== undefined ||
    typeof actor.goal_id !== "string" ||
    typeof actor.agent_id !== "string"
  ) {
    return false;
  }
  let boundary = observedTime(prior.completed_at);
  const seen = new Set([prior.client_turn_id]);
  for (let i = later.length - 1; i >= 0; i--) {
    const row = jsonObject(later[i]);
    const next = jsonObject(row?.request);
    const result = jsonObject(row?.execution);
    const receipt = jsonObject(row?.receipt);
    const lineage = jsonObject(receipt?.lineage);
    const client = row?.client_turn_id;
    const start = observedTime(row?.created_at);
    const end = observedTime(row?.completed_at);
    if (
      !boundary ||
      !start ||
      !end ||
      start < boundary ||
      end < start ||
      !row ||
      row.session_id !== actor.session_id ||
      row.status !== "completed" ||
      row.origin !== "native_loopx" ||
      row.loopx_execution !== true ||
      row._automatic_continuation !== true ||
      row.same_actor !== true ||
      row.delivery !== false ||
      row.other_work !== false ||
      typeof client !== "string" ||
      seen.has(client) ||
      next?.operation !== "native_turn" ||
      next.work_kind !== "native_turn" ||
      next.host !== request.host ||
      next.turn_instance_id !== "managed-session." + client.slice("managed.".length) ||
      result?.schema_version !== "loopx_turn_execution_v0" ||
      result.mode !== "run_once" ||
      receipt?.schema_version !== "loopx_turn_receipt_validation_v0" ||
      receipt.ok !== true ||
      receipt.status !== result.status ||
      receipt.result_kind !== result.result_kind ||
      typeof receipt.turn_key !== "string" ||
      !ENVELOPED_SHA256_PATTERN.test(receipt.turn_key) ||
      receipt.turn_key !== result.resume_turn_key ||
      lineage?.goal_id !== actor.goal_id ||
      lineage.agent_id !== actor.agent_id
    ) {
      return false;
    }
    seen.add(client);
    boundary = end;
    const todo = lineage.todo_id;
    const obligation = lineage.replan_obligation_id;
    if (todo === "") {
      if (
        typeof obligation !== "string" ||
        !obligation ||
        next.todo_id !== null ||
        row.choice !== false ||
        row.selection !== null ||
        !client.startsWith("managed.replan.") ||
        !(
          (result.result_kind === "replan_required" &&
            result.status === "committed" &&
            result.ok === true) ||
          (result.result_kind === "validation_failed" &&
            result.status === "failed" &&
            result.ok === false)
        )
      ) {
        return false;
      }
    } else {
      if (
        typeof todo !== "string" ||
        !todo ||
        todo.trim() !== todo ||
        todo === request.todo_id ||
        obligation != null ||
        !client.startsWith("managed.advancement.") ||
        result.ok !== true ||
        result.status !== "committed" ||
        result.result_kind !== "validated_progress"
      ) {
        return false;
      }
      if (row.choice === true) {
        if (
          next.todo_id !== null ||
          row.selection !== todo ||
          row.selected_from_choices !== true
        ) {
          return false;
        }
      } else if (
        row.choice !== false ||
        next.todo_id !== todo ||
        row.selection !== null
      ) {
        return false;
      }
    }
    const identity = settlementIdentity({
      goal_id: actor.goal_id,
      agent_id: actor.agent_id,
      todo_id: todo,
      turn_instance_id: next.turn_instance_id,
      replan_obligation_id: typeof obligation === "string" ? obligation : null,
    });
    if (identity.effect_id !== receipt.settlement_effect_id) return false;
  }
  return true;
}

/** Resume only the remaining settlement of one already validated managed Turn. */
export function recoverableProgress(
  session: JsonObject,
  request: JsonObject,
  actor: JsonObject,
  facts: JsonObject,
): { lease_key?: string } | null {
  const prior = jsonObject(facts.prior);
  const failure = jsonObject(facts.failure);
  const journal = jsonObject(facts.journal);
  const host = jsonObject(journal?.host);
  const identity = jsonObject(facts.identity);
  const selected = jsonObject(facts.selected);
  const inspection = jsonObject(facts.inspection);
  const recovery = jsonObject(inspection?.recovery_decision);
  const recorded = jsonObject(inspection?.recorded_effects);
  const validation = jsonObject(journal?.task_validation);
  const todo = jsonObject(facts.todo);
  const admitted = jsonObject(facts.admitted);
  const key = failure?.resume_turn_key;
  if (
    session.continue_goal !== true ||
    session.active_turn_id ||
    request.work_kind !== "native_turn" ||
    request.registered_watch !== undefined ||
    request.creation_request !== undefined ||
    prior?.status !== "completed" ||
    prior.origin !== "native_loopx" ||
    prior.loopx_execution !== true ||
    prior.session_id !== actor.session_id ||
    typeof prior.client_turn_id !== "string" ||
    !prior.client_turn_id.startsWith("managed.") ||
    request.turn_instance_id !==
      "managed-session." + prior.client_turn_id.slice("managed.".length) ||
    failure?.ok !== false ||
    failure.schema_version !== "loopx_turn_execution_v0" ||
    failure.mode !== "run_once" ||
    typeof key !== "string" ||
    !ENVELOPED_SHA256_PATTERN.test(key) ||
    journal?.schema_version !== "loopx_turn_journal_v0" ||
    journal.turn_key !== key ||
    journal.goal_id !== actor.goal_id ||
    journal.host_attempt_count !== 1 ||
    host?.kind !== request.host ||
    host?.executable !== "built-in" ||
    journal.result_kind !== "validated_progress" ||
    journal.validation_stage !== "task_postcondition" ||
    validation?.ok !== true ||
    validation.status !== "passed" ||
    inspection?.schema_version !== "loopx_turn_journal_inspection_v1" ||
    inspection.ok !== true ||
    inspection.goal_matches !== true ||
    inspection.owner_matches !== true ||
    inspection.turn_key_matches !== true ||
    inspection.journal_consistent !== true ||
    inspection.journal_status !== journal.status ||
    recovery?.reinvoke_host !== false ||
    recorded?.host_invoked !== true ||
    identity?.goal_id !== actor.goal_id ||
    identity?.agent_id !== actor.agent_id ||
    identity?.turn_instance_id !== request.turn_instance_id ||
    typeof identity?.todo_id !== "string" ||
    !matchesOriginalTask(
      identity.todo_id,
      request,
      failure,
      prior._automatic_continuation,
    ) ||
    selected?.todo_id !== identity.todo_id ||
    selected.agent_id !== actor.agent_id
  ) {
    return null;
  }

  const leaseFailure = failure.error_code === "refresh_task_lease_unavailable";
  const original = jsonObject(failure.journal_observation);
  const observed =
    original?.scope === "original_turn" && original.status === "observed";
  const contended =
    failure.error_code === "lock_acquire_timeout" &&
    failure.status === undefined &&
    failure.result_kind === undefined &&
    observed &&
    preparedWriteback(original);
  const schedulerRead = interruptedSchedulerRead(failure);
  if (
    !leaseFailure &&
    !contended &&
    !schedulerRead &&
    !(
      observed &&
      (preparedSpend(original) ||
        (journal.status === "committed" && rejectedSpend(failure, original)))
    )
  ) {
    return null;
  }

  const displaced = facts.later !== undefined;
  if (displaced && !independentReplies(facts.later, prior, actor, request)) {
    return null;
  }

  if (journal.status === "committed") {
    return recovery.action === "return_existing" &&
      inspection.replay_legal === true &&
      recorded.state_written === true &&
      recorded.quota_spent === true
      ? {}
      : null;
  }
  if (schedulerRead || awaitingScheduler(inspection)) {
    const bound = settlementIdentityFromPlan({
      settlement_plan: { identity },
    }).value;
    const run = jsonObject(facts.spend_run);
    return schedulerRead &&
      awaitingScheduler(inspection) &&
      facts.settled === true &&
      bound?.binding_kind === "todo" &&
      journal.scheduler === undefined &&
      journal.effect_attempts === undefined &&
      run?.classification === "quota_slot_spent" &&
      run.effect_ref === bound.effect_id + "#quota_spend" &&
      run.goal_id === actor.goal_id &&
      run.agent_id === actor.agent_id
      ? {}
      : null;
  }
  if (preparedSpend(inspection)) {
    const attempt = jsonObject(facts.attempt);
    const run = jsonObject(facts.spend_run);
    return facts.writeback_confirmed === true &&
      typeof identity.effect_id === "string" &&
      attempt?.status === "prepared" &&
      attempt.effect_ref === identity.effect_id + "#quota_spend" &&
      run?.classification === "quota_slot_spent" &&
      run.effect_ref === attempt.effect_ref &&
      run.goal_id === actor.goal_id &&
      run.agent_id === actor.agent_id
      ? {}
      : null;
  }
  if (contended || displaced) {
    const attempt = jsonObject(facts.writeback_attempt);
    const bound = settlementIdentityFromPlan({
      settlement_plan: { identity },
    }).value;
    if (
      bound?.binding_kind !== "todo" ||
      attempt?.status !== "prepared" ||
      attempt.effect_ref !== bound.effect_id + "#durable_writeback" ||
      !isDeepStrictEqual(facts.observed_effects, {
        writeback: "writeback_missing",
        spend: "receipt_missing",
        recorded: false,
      })
    ) {
      return null;
    }
  }
  if (
    !(leaseFailure || contended) ||
    !preparedWriteback(inspection) ||
    todo?.todo_id !== identity.todo_id ||
    todo.status !== "open" ||
    todo.claimed_by !== actor.agent_id ||
    todo.role !== "agent" ||
    todo.task_class !== "advancement_task" ||
    typeof todo.content_revision !== "string" ||
    !ENVELOPED_SHA256_PATTERN.test(todo.content_revision) ||
    admitted?.content_revision !== todo.content_revision ||
    admitted.todo_id !== todo.todo_id ||
    admitted.agent_id !== actor.agent_id ||
    admitted.claimed_by !== actor.agent_id ||
    validation.validator_kind !== "undeclared_progress_boundary" ||
    facts.validation_reason !== "no_declaration" ||
    todo.completion_validation_required === true
  ) {
    return null;
  }

  const execution = jsonObject(facts.preparation);
  const proof = jsonObject(execution?.lease_proof);
  const lease = jsonObject(facts.lease);
  const version = lease?.version;
  const epoch = lease?.lease_epoch;
  const positive = (x: unknown): x is number =>
    typeof x === "number" && Number.isSafeInteger(x) && x > 0;
  if (
    execution?.handoff_mode !== "hard_lease" ||
    execution.delivery_allowed !== true ||
    execution.agent_id !== actor.agent_id ||
    execution.todo_id !== todo.todo_id ||
    lease?.schema_version !== "task_lease_v0" ||
    typeof facts.lease_active !== "boolean" ||
    lease.goal_id !== actor.goal_id ||
    lease.owner !== actor.agent_id ||
    lease.todo_id !== todo.todo_id ||
    typeof facts.writeback_source !== "string" ||
    !BARE_SHA256_PATTERN.test(facts.writeback_source) ||
    !positive(version) ||
    !positive(epoch) ||
    !positive(proof?.expected_version) ||
    !positive(execution.lease_epoch) ||
    proof.idempotency_key !== request.turn_instance_id
  ) {
    return null;
  }

  const delta = version - proof.expected_version;
  if (delta < 0 || epoch - execution.lease_epoch !== delta) return null;
  const prefix =
    "progress." +
    createHash("sha256")
      .update(
        JSON.stringify([
          key,
          facts.writeback_source,
          request.turn_instance_id,
          proof.expected_version,
          execution.lease_epoch,
        ]),
      )
      .digest("hex") +
    ".validation-recovery.";
  if (delta === 0) {
    const expired = observedTime(lease.expires_at);
    const completed = observedTime(prior.completed_at);
    const released = observedTime(lease.released_at);
    if (
      lease.idempotency_key !== proof.idempotency_key ||
      facts.lease_active ||
      !completed ||
      !expired
    ) {
      return null;
    }
    if (contended) {
      const started = observedTime(prior.created_at);
      const acquired = observedTime(lease.acquired_at);
      if (
        lease.status !== "released" ||
        !started ||
        !acquired ||
        !released ||
        acquired < started ||
        released < acquired ||
        released > completed
      ) {
        return null;
      }
    } else if (
      expired > completed ||
      !(
        lease.status === "active" ||
        (lease.status === "released" && released && released >= expired)
      )
    ) {
      return null;
    }
  } else if (
    lease.idempotency_key !== prefix + (version - 1) ||
    !(lease.status === "active" || (lease.status === "released" && !facts.lease_active))
  ) {
    return null;
  }
  return { lease_key: prefix + (facts.lease_active ? version - 1 : version) };
}

function hasWorktreeRegistration(session: JsonObject): boolean {
  return (
    typeof session.managed_worktree_registration === "string" &&
    BARE_SHA256_PATTERN.test(session.managed_worktree_registration)
  );
}

function matchesReplanAttempt(
  prior: JsonObject,
  request: JsonObject,
  operation: string,
  obligation: unknown,
): boolean {
  if (obligation == null) return !operation.startsWith("replan.");
  if (typeof obligation !== "string" || !obligation || request.todo_id != null) {
    return false;
  }
  const replan =
    "replan." + createHash("sha256").update(obligation).digest("hex").slice(0, 40);
  const attempt =
    prior.status === "failed" && operation.endsWith(".precommit-retry")
      ? operation.slice(0, -".precommit-retry".length)
      : operation;
  if (attempt === replan) return true;
  const prefix = replan + ".review.";
  const index = attempt.slice(prefix.length);
  return (
    prior.automatic_advancement === true &&
    attempt.startsWith(prefix) &&
    /^[1-9][0-9]*$/u.test(index) &&
    Number.isSafeInteger(Number(index))
  );
}

function sameWorkAfterHandoff(
  session: JsonObject,
  request: JsonObject,
  prior: JsonObject,
  receiverStart?: bigint,
): boolean {
  const history = session.upstream_context_history;
  const previous = Array.isArray(history) ? jsonObject(history.at(-1)) : null;
  const source = managedEndpointForExecutor(previous?.agent_id);
  if (
    !previous ||
    !source ||
    previous.agent_id === session.agent_id ||
    typeof previous.thread_id !== "string" ||
    !previous.thread_id ||
    typeof session.upstream_thread_id !== "string" ||
    !session.upstream_thread_id ||
    previous.thread_id === session.upstream_thread_id ||
    !isDeepStrictEqual(prior.loopx_request, { ...request, host: source.host })
  ) {
    return false;
  }
  if (previous.handoff_at === undefined) {
    return (
      source.host !== request.host &&
      (receiverStart === undefined || (Array.isArray(history) && history.length === 1))
    );
  }
  const end =
    typeof prior.completed_at === "string"
      ? parseTodoTimestampMicros(prior.completed_at)
      : null;
  const cutover =
    typeof previous.handoff_at === "string"
      ? parseTodoTimestampMicros(previous.handoff_at)
      : null;
  return (
    end !== null &&
    cutover !== null &&
    end <= cutover &&
    (receiverStart === undefined || cutover <= receiverStart)
  );
}

function unboundSelection(
  prior: JsonObject,
  request: JsonObject,
  basis: JsonObject,
  moved: boolean,
): boolean {
  const event = jsonObject(basis.selection_event);
  const choice = jsonObject(event?.agent_selection);
  const completed =
    prior.status === "completed" &&
    isDeepStrictEqual(jsonObject(prior.response)?.native_loopx, event);
  const interrupted =
    moved && prior.status === "interrupted" && prior.response === null;
  return (
    !!event &&
    (completed || interrupted) &&
    prior.has_error === false &&
    prior.error_code === null &&
    typeof prior.started_at === "string" &&
    typeof prior.first_event_at === "string" &&
    event.ok === false &&
    event.schema_version === "loopx_turn_execution_v0" &&
    event.mode === "run_once" &&
    event.effects_scope === "current_invocation" &&
    choice?.host_invoked === true &&
    choice.todo_id === null &&
    Object.keys(choice).every((k) => ["host_invoked", "todo_id", "usage"].includes(k)) &&
    isDeepStrictEqual(event.effects, {
      host_invoked: true,
      state_written: true,
      scheduler_acknowledged: false,
      quota_spent: false,
    }) &&
    Object.keys(event).every((k) =>
      [
        "ok",
        "schema_version",
        "mode",
        "effects",
        "effects_scope",
        "agent_selection",
        "error_code",
        "selection_required",
        "turn_instance_id",
      ].includes(k),
    ) &&
    ((event.error_code === undefined &&
      event.selection_required === undefined &&
      event.turn_instance_id === undefined) ||
      (event.error_code === "action_selection_required" &&
        event.selection_required === true &&
        event.turn_instance_id === request.turn_instance_id))
  );
}

function receiverSelection(
  session: JsonObject,
  request: JsonObject,
  prior: JsonObject,
  basis: JsonObject,
): boolean {
  const source = jsonObject(basis.selection_source);
  const instance = String(request.turn_instance_id).slice(0, -".precommit-retry".length);
  const end =
    typeof source?.completed_at === "string"
      ? parseTodoTimestampMicros(source.completed_at)
      : null;
  const start =
    typeof prior.started_at === "string"
      ? parseTodoTimestampMicros(prior.started_at)
      : null;
  return (
    !!source &&
    prior.status === "completed" &&
    source.session_id === session.session_id &&
    source.origin === "native_loopx" &&
    source.client_turn_id ===
      "managed." + instance.slice("managed-session.".length) &&
    end !== null &&
    start !== null &&
    end < start &&
    sameWorkAfterHandoff(session, { ...request, turn_instance_id: instance }, source, start)
  );
}

/** Qualify one bounded pre-start / host-capability-gated retry of the original Turn. */
export function qualifyPreStartContinuationRetry(
  session: JsonObject,
  request: JsonObject,
  basis: JsonObject,
  capabilities?: HostExecutionCapabilities,
): boolean {
  const prior = jsonObject(basis.prior);
  const response = jsonObject(prior?.response);
  const result = jsonObject(response?.native_loopx);
  const effects = jsonObject(result?.effects);
  const actor = requireJsonObject(request.actor, "managed actor");
  const instance = String(request.turn_instance_id);
  const operation = instance.slice("managed-session.".length);
  if (
    session.continue_goal !== true ||
    request.work_kind !== "native_turn" ||
    request.creation_request !== undefined ||
    !instance.startsWith("managed-session.") ||
    !prior ||
    prior.session_id !== session.session_id ||
    prior.client_turn_id !== "managed." + operation ||
    prior.origin !== "native_loopx" ||
    prior.loopx_execution !== true ||
    prior.delta_count !== 0 ||
    prior.upstream_turn_id != null ||
    basis.cooled !== true ||
    basis.before_start !== true ||
    !matchesReplanAttempt(prior, request, operation, basis.obligation)
  ) {
    return false;
  }
  const hostCaps =
    capabilities ??
    resolveHostExecutionCapabilities({
      host: request.host,
      executor_id: session.agent_id,
    });
  const canProveIdleThread = hostCaps.supports_idle_thread_non_execution_proof;
  const canRetryAccountAuth = hostCaps.supports_native_account_auth_retry;
  const sameRequest = isDeepStrictEqual(prior.loopx_request, request);
  const automatic =
    prior.automatic_advancement === true &&
    basis.journal === "absent" &&
    basis.obligation == null &&
    request.registered_watch === undefined &&
    request.idle_delegation === undefined &&
    operation.startsWith("advancement.") &&
    (request.advancement_choices !== undefined || request.todo_id != null) &&
    session.status === "ready" &&
    session.active_turn_id == null;
  const moved =
    hostCaps.supports_executor_handoff &&
    automatic &&
    sameWorkAfterHandoff(session, request, prior);
  if (basis.selection_event !== undefined) {
    const receiver = operation.endsWith(".precommit-retry");
    return (
      automatic &&
      (sameRequest || moved) &&
      request.advancement_choices !== undefined &&
      /^advancement\.choice\.[a-f0-9]{40}(?:\.progress\.[1-9][0-9]*)?(?:\.precommit-retry)?$/u.test(
        operation,
      ) &&
      (receiver
        ? sameRequest && receiverSelection(session, request, prior, basis)
        : basis.selection_source === undefined) &&
      unboundSelection(prior, request, basis, moved)
    );
  }
  if (!sameRequest && !moved) {
    const legacyChoice =
      prior.automatic_advancement === undefined &&
      request.advancement_choices !== undefined;
    if (
      !canProveIdleThread ||
      basis.journal !== "absent" ||
      basis.obligation != null ||
      (!legacyChoice && prior.automatic_advancement !== true) ||
      request.registered_watch !== undefined ||
      !operation.startsWith("advancement.") ||
      (request.advancement_choices === undefined && request.todo_id === null) ||
      typeof session.managed_worktree !== "string" ||
      actor.workspace_path !== session.managed_worktree ||
      !hasWorktreeRegistration(session) ||
      !isDeepStrictEqual(prior.loopx_request, {
        ...request,
        actor: { ...actor, workspace_path: session.managed_workspace_path },
      })
    ) {
      return false;
    }
  }
  const changed = result?.error_code === "quota_canonical_source_changed";
  const refused = changed || result?.error_code === "lock_acquire_timeout";
  if (!sameRequest && moved && !refused) return false;
  if (prior.status === "failed") {
    return (
      canRetryAccountAuth &&
      prior.error_code === "model_auth_unavailable" &&
      prior.started_at === null &&
      prior.first_event_at === null &&
      prior.response === null &&
      prior.upstream_turn_id === null &&
      basis.journal === "absent" &&
      !operation.endsWith(".admission-retry")
    );
  }
  if (
    prior.status !== "completed" ||
    prior.error_code != null ||
    prior.has_error === true ||
    !result ||
    result.schema_version !== "loopx_turn_execution_v0" ||
    result.mode !== "run_once" ||
    result.ok !== false ||
    (result.replayed != null && result.replayed !== false) ||
    !effects
  ) {
    return false;
  }
  if (result.error_code === "stale_goal_authority") {
    const launch = jsonObject(basis.refused_launch);
    const original = jsonObject(basis.observation);
    const current = jsonObject(basis.inspection);
    return (
      canProveIdleThread &&
      sameRequest &&
      prior.automatic_advancement === true &&
      basis.obligation == null &&
      (session.upstream_context_history == null ||
        isDeepStrictEqual(session.upstream_context_history, [])) &&
      /^advancement\.[a-f0-9]{40}(?:\.progress\.[1-9][0-9]*)?$/.test(operation) &&
      request.registered_watch === undefined &&
      request.advancement_choices === undefined &&
      typeof request.todo_id === "string" &&
      !!request.todo_id &&
      result.agent_selection == null &&
      result.effects_scope === "current_invocation" &&
      result.receipt == null &&
      result.result_kind == null &&
      result.status == null &&
      result.quota_slot_spend_count == null &&
      basis.journal === "unknown" &&
      isDeepStrictEqual(effects, {
        host_invoked: null,
        state_written: null,
        quota_spent: null,
        scheduler_acknowledged: null,
      }) &&
      typeof basis.idle_thread === "string" &&
      !!basis.idle_thread &&
      session.upstream_thread_id === basis.idle_thread &&
      typeof result.resume_turn_key === "string" &&
      ENVELOPED_SHA256_PATTERN.test(result.resume_turn_key) &&
      launch?.source_thread_id === basis.idle_thread &&
      launch.turn_key === result.resume_turn_key &&
      launch.attempts === 1 &&
      launch.result_present === false &&
      launch.settlement_phase === "open" &&
      launch.recorded === false &&
      original?.scope === "original_turn" &&
      original.status === "observed" &&
      unresolvedHostStart(original) &&
      current?.schema_version === "loopx_turn_journal_inspection_v1" &&
      current.ok === true &&
      current.goal_matches === true &&
      current.owner_matches === true &&
      current.turn_key_matches === true &&
      isDeepStrictEqual(current.host_attempt_usage, {
        recorded_attempts: 1,
        measurements: [],
        unobserved_attempts: 1,
      }) &&
      unresolvedHostStart(current)
    );
  }
  if (
    effects.state_written !== false ||
    effects.quota_spent !== false ||
    effects.scheduler_acknowledged !== false
  ) {
    return false;
  }
  if (refused) {
    if (
      (changed || !canProveIdleThread) &&
      ((!sameRequest && !moved) || prior.automatic_advancement !== true)
    ) {
      return false;
    }
    const selection = jsonObject(result.agent_selection);
    return (
      result.effects_scope === "current_invocation" &&
      effects.host_invoked === false &&
      (result.agent_selection == null ||
        (selection?.host_invoked === false && selection.todo_id == null)) &&
      result.resume_turn_key == null &&
      (result.quota_slot_spend_count == null || result.quota_slot_spend_count === 0) &&
      result.status == null &&
      result.result_kind == null &&
      result.receipt == null &&
      basis.journal === "absent"
    );
  }
  if (!canProveIdleThread) return false;
  const receipt = jsonObject(result.receipt);
  const lineage = jsonObject(receipt?.lineage);
  const eligibility = jsonObject(receipt?.commit_eligibility);
  const inspection = jsonObject(basis.inspection);
  const recovery = jsonObject(inspection?.recovery_decision);
  return (
    basis.obligation != null &&
    basis.journal === "zero_write" &&
    typeof basis.idle_thread === "string" &&
    !!basis.idle_thread &&
    session.upstream_thread_id === basis.idle_thread &&
    effects.host_invoked === true &&
    result.status === "failed" &&
    result.result_kind === "host_failure" &&
    result.replayed === false &&
    result.quota_slot_spend_count === 0 &&
    result.agent_selection == null &&
    eligibility?.writeback === false &&
    eligibility.quota_spend === false &&
    eligibility.scheduler_ack === false &&
    typeof result.resume_turn_key === "string" &&
    ENVELOPED_SHA256_PATTERN.test(result.resume_turn_key) &&
    receipt?.turn_key === result.resume_turn_key &&
    receipt.status === "failed" &&
    receipt.result_kind === "host_failure" &&
    receipt.failed_phase === "host_execute" &&
    isDeepStrictEqual(receipt.completed_phases, []) &&
    lineage?.goal_id === actor.goal_id &&
    lineage?.agent_id === actor.agent_id &&
    lineage?.replan_obligation_id === basis.obligation &&
    inspection?.schema_version === "loopx_turn_journal_inspection_v1" &&
    inspection.ok === true &&
    inspection.journal_consistent === true &&
    inspection.journal_status === "failed" &&
    inspection.goal_matches === true &&
    inspection.owner_matches === true &&
    inspection.turn_key_matches === true &&
    isDeepStrictEqual(inspection.completed_phases, []) &&
    recovery?.action === "continue" &&
    recovery.retry_failed === true &&
    recovery.can_continue === true &&
    recovery.reinvoke_host === true &&
    recovery.resume_from === "host_execute"
  );
}

function makeActionVerdict(
  action: NextExecutionActionKind,
  hostCapabilities: HostExecutionCapabilities,
  fields: {
    reason_code: string;
    boundary_kind?: NextExecutionBoundaryKind;
    may_invoke_host: boolean;
    may_write_state: boolean;
    may_spend_quota: boolean;
    reinvoke_host?: boolean;
    preserves_turn_identity?: boolean;
    extra?: JsonObject;
  },
): JsonObject {
  return {
    schema_version: NEXT_EXECUTION_ACTION_SCHEMA_VERSION,
    action,
    reason_code: fields.reason_code,
    ...(fields.boundary_kind ? { boundary_kind: fields.boundary_kind } : {}),
    may_invoke_host: fields.may_invoke_host,
    may_write_state: fields.may_write_state,
    may_spend_quota: fields.may_spend_quota,
    reinvoke_host: fields.reinvoke_host ?? fields.may_invoke_host,
    preserves_turn_identity: fields.preserves_turn_identity ?? false,
    host_capabilities: hostCapabilities,
    ...(fields.extra ?? {}),
  };
}

function priorAttemptHasUnknownEffects(
  basis: JsonObject,
  hostCapabilities: HostExecutionCapabilities,
): boolean {
  const prior = jsonObject(basis.prior);
  const result = jsonObject(jsonObject(prior?.response)?.native_loopx);
  const effects = jsonObject(result?.effects);
  if (
    basis.journal === "unknown" ||
    prior?.upstream_turn_id != null ||
    (typeof prior?.delta_count === "number" && prior.delta_count > 0) ||
    effects?.host_invoked === null
  ) {
    return true;
  }
  if (
    effects?.host_invoked === true &&
    basis.selection_event === undefined &&
    !hostCapabilities.supports_idle_thread_non_execution_proof
  ) {
    return true;
  }
  if (
    effects?.host_invoked === true &&
    basis.selection_event === undefined &&
    hostCapabilities.supports_idle_thread_non_execution_proof &&
    (typeof basis.idle_thread !== "string" || !basis.idle_thread)
  ) {
    return true;
  }
  return false;
}

interface ResolvedDecisionEnvelopeRoute {
  route: LoopXTurnRouteValue;
  capabilityAction: JsonObject | null;
  userActionRequired: boolean;
  work: JsonObject | null;
}

function resolveDecisionEnvelopeRoute(
  decision: JsonObject,
  params: JsonObject,
): ResolvedDecisionEnvelopeRoute | null {
  const historical = jsonObject(params.historical_route_text) ?? undefined;
  const isCompleteDecision =
    decision.schema_version === COMPLETE_TURN_DECISION_VERSION ||
    Object.hasOwn(decision, "contract_binding");
  if (isCompleteDecision) {
    try {
      const checked = completePlanningFacts({
        payload: decision,
        source_number_tokens: params.decision_source_number_tokens,
      });
      const work = jsonObject(checked.work);
      return {
        route: checked.route as LoopXTurnRouteValue,
        capabilityAction: jsonObject(jsonObject(work?.action)?.capability_intent),
        userActionRequired: jsonObject(work?.user)?.action_required === true,
        work,
      };
    } catch {
      return {
        route: "contract_error",
        capabilityAction: null,
        userActionRequired: false,
        work: null,
      };
    }
  }

  const isTurnEnvelope =
    decision.schema_version === TURN_ENVELOPE_SCHEMA_VERSION ||
    Object.hasOwn(decision, "action_signature");
  if (isTurnEnvelope) {
    try {
      const route = turnEnvelopeRoute(decision, historical);
      return {
        route,
        capabilityAction: jsonObject(jsonObject(decision.action)?.capability_intent),
        userActionRequired: jsonObject(decision.user)?.action_required === true,
        work: decision,
      };
    } catch {
      return {
        route: "contract_error",
        capabilityAction: null,
        userActionRequired: false,
        work: null,
      };
    }
  }

  const hasCapabilityIntent =
    decision.effective_action === EffectiveAction.GOVERNED_CAPABILITY_INTENT ||
    decision.pending_capability_intent != null ||
    decision.capability_intent_execution_allowed === true ||
    Object.hasOwn(jsonObject(decision.action) ?? {}, "capability_intent");
  if (hasCapabilityIntent) {
    try {
      const envelope = buildTurnEnvelope({
        payload: decision,
        scheduler_execution_args: "",
        source_number_tokens: params.decision_source_number_tokens,
      });
      const route = turnEnvelopeRoute(envelope);
      return {
        route,
        capabilityAction: jsonObject(jsonObject(envelope.action)?.capability_intent),
        userActionRequired: jsonObject(envelope.user)?.action_required === true,
        work: envelope,
      };
    } catch {
      return {
        route: "contract_error",
        capabilityAction: null,
        userActionRequired: false,
        work: null,
      };
    }
  }

  return null;
}

function decisionRequiresUserAction(
  decision: JsonObject,
  envelopeRoute: ResolvedDecisionEnvelopeRoute | null,
): boolean {
  return (
    decision.requires_user_action === true ||
    decision.action_required === true ||
    jsonObject(decision.user)?.action_required === true ||
    jsonObject(jsonObject(decision.interaction_contract)?.user_channel)
      ?.action_required === true ||
    decision.effective_action === EffectiveAction.OPERATOR_GATE_NOTIFY ||
    envelopeRoute?.userActionRequired === true
  );
}

function checkCadenceCooldownGate(
  decision: JsonObject,
  hostCapabilities: HostExecutionCapabilities,
): JsonObject | null {
  const cadence = jsonObject(decision.automation_cadence_readback);
  const eligibility = jsonObject(cadence?.eligibility);
  if (eligibility?.eligible_now === false) {
    return makeActionVerdict("hold_boundary", hostCapabilities, {
      reason_code: "automation_cadence_cooldown",
      boundary_kind: "cadence_interval",
      may_invoke_host: false,
      may_write_state: false,
      may_spend_quota: false,
      extra:
        typeof eligibility.next_eligible_at_ms === "number"
          ? { next_eligible_at_ms: eligibility.next_eligible_at_ms }
          : {},
    });
  }
  return null;
}

function checkLiveDecisionGates(
  decision: JsonObject,
  hostCapabilities: HostExecutionCapabilities,
  params: JsonObject,
): JsonObject | null {
  const cooldown = checkCadenceCooldownGate(decision, hostCapabilities);
  if (cooldown !== null) return cooldown;

  const prep = jsonObject(decision.execution_preparation);
  if (
    prep?.state === "blocked_by_conflict" &&
    (prep.reason_code === "todo_lease_conflict" ||
      prep.reason_code === "active_lease_owned_by_other_agent")
  ) {
    return makeActionVerdict("wait_for_active_lease", hostCapabilities, {
      reason_code: String(prep.reason_code),
      may_invoke_host: false,
      may_write_state: false,
      may_spend_quota: false,
      extra: typeof prep.todo_id === "string" ? { todo_id: prep.todo_id } : {},
    });
  }

  const leaseHold = jsonObject(params.lease_hold);
  if (leaseHold) {
    const candidates = Array.isArray(leaseHold.candidate_todo_ids)
      ? leaseHold.candidate_todo_ids.filter(
          (id): id is string => typeof id === "string" && id.length > 0,
        )
      : [];
    const heldSet = new Set(
      Array.isArray(leaseHold.active_lease_todo_ids)
        ? leaseHold.active_lease_todo_ids.filter(
            (id): id is string => typeof id === "string" && id.length > 0,
          )
        : [],
    );
    if (candidates.length > 0 && candidates.every((id) => heldSet.has(id))) {
      return makeActionVerdict("wait_for_active_lease", hostCapabilities, {
        reason_code: "all_runnable_candidates_leased",
        may_invoke_host: false,
        may_write_state: false,
        may_spend_quota: false,
        extra: { held_todo_ids: candidates },
      });
    }
  }

  const workspaceGuard = jsonObject(decision.workspace_guard);
  if (
    decision.effective_action === EffectiveAction.AGENT_WORKSPACE_REPAIR ||
    (workspaceGuard?.blocks_delivery === true &&
      decision.normal_delivery_allowed !== true &&
      decision.effective_action !== EffectiveAction.AUTONOMOUS_REPLAN_REQUIRED)
  ) {
    return makeActionVerdict("hold_boundary", hostCapabilities, {
      reason_code: "independent_worktree_required",
      boundary_kind: "workspace",
      may_invoke_host: false,
      may_write_state: false,
      may_spend_quota: false,
      extra: { workspace_repair_allowed: decision.workspace_repair_allowed === true },
    });
  }

  if (
    decision.requires_user_action === true ||
    decision.action_required === true ||
    jsonObject(decision.user)?.action_required === true ||
    jsonObject(jsonObject(decision.interaction_contract)?.user_channel)
      ?.action_required === true ||
    decision.effective_action === EffectiveAction.OPERATOR_GATE_NOTIFY
  ) {
    return makeActionVerdict("hold_boundary", hostCapabilities, {
      reason_code: "user_action_required",
      boundary_kind: "stop",
      may_invoke_host: false,
      may_write_state: false,
      may_spend_quota: false,
    });
  }

  if (decision.effective_action === EffectiveAction.TERMINAL_NO_FOLLOWUP) {
    return makeActionVerdict("hold_boundary", hostCapabilities, {
      reason_code: "terminal_no_followup",
      boundary_kind: "stop",
      may_invoke_host: false,
      may_write_state: false,
      may_spend_quota: false,
    });
  }

  return null;
}

export function decideNextExecutionAction(
  params: JsonObject,
  evaluateReplanFollowups?: ReplanFollowupEvaluator,
): JsonObject {
  const managedSettlement = jsonObject(params.managed_settlement);
  const managedRetry = jsonObject(params.managed_retry);
  const inferredSession = jsonObject(
    managedSettlement?.session ?? managedRetry?.session,
  );
  const inferredRequest = jsonObject(
    managedSettlement?.request ?? managedRetry?.request,
  );
  const hostCapabilities = resolveHostExecutionCapabilities({
    host: params.host ?? inferredRequest?.host,
    executor_id: params.executor_id ?? inferredSession?.agent_id,
  });

  if (managedSettlement !== null) {
    const session = requireJsonObject(managedSettlement.session, "managed Session");
    const request = requireJsonObject(managedSettlement.request, "native Turn request");
    const actor = requireJsonObject(managedSettlement.actor, "managed Session actor");
    const facts = requireJsonObject(managedSettlement.facts, "managed progress facts");
    const allowed =
      managedSettlement.allow === undefined || managedSettlement.allow === true;
    const resolution = allowed
      ? recoverableProgress(session, request, actor, facts)
      : null;
    if (resolution !== null) {
      const journal = jsonObject(facts.journal);
      const alreadyCommitted = journal?.status === "committed";
      return makeActionVerdict("retry_original_settlement", hostCapabilities, {
        reason_code: alreadyCommitted
          ? "confirm_committed_original_settlement"
          : "resume_validated_original_settlement",
        may_invoke_host: false,
        may_write_state: !alreadyCommitted,
        may_spend_quota: !alreadyCommitted,
        reinvoke_host: false,
        preserves_turn_identity: true,
        extra:
          resolution.lease_key !== undefined
            ? { lease_key: resolution.lease_key }
            : {},
      });
    }
    const inspection = jsonObject(facts.inspection);
    const recovery = jsonObject(inspection?.recovery_decision);
    if (
      inspection?.journal_consistent === false ||
      recovery?.reason === "host_outcome_unknown"
    ) {
      return makeActionVerdict("hold_unknown_effects", hostCapabilities, {
        reason_code: String(recovery?.reason || "journal_inconsistent"),
        may_invoke_host: false,
        may_write_state: false,
        may_spend_quota: false,
      });
    }
    return makeActionVerdict("hold_boundary", hostCapabilities, {
      reason_code: "settlement_recovery_not_admitted",
      boundary_kind: "generation",
      may_invoke_host: false,
      may_write_state: false,
      may_spend_quota: false,
    });
  }

  if (managedRetry !== null) {
    const session = requireJsonObject(managedRetry.session, "managed Session");
    const request = requireJsonObject(managedRetry.request, "native Turn request");
    const basis = requireJsonObject(managedRetry.basis, "prior attempt");
    const allowed =
      (managedRetry.allow === undefined || managedRetry.allow === true) &&
      qualifyPreStartContinuationRetry(session, request, basis, hostCapabilities);
    if (allowed) {
      return makeActionVerdict("resume_original_turn", hostCapabilities, {
        reason_code: "verified_zero_effect_prestart_retry",
        may_invoke_host: true,
        may_write_state: true,
        may_spend_quota: true,
        reinvoke_host: true,
        preserves_turn_identity: true,
      });
    }
    if (priorAttemptHasUnknownEffects(basis, hostCapabilities)) {
      return makeActionVerdict("hold_unknown_effects", hostCapabilities, {
        reason_code: "unproven_prior_host_effects",
        may_invoke_host: false,
        may_write_state: false,
        may_spend_quota: false,
      });
    }
    return makeActionVerdict("hold_boundary", hostCapabilities, {
      reason_code: "prestart_retry_not_admitted",
      boundary_kind: basis.cooled === false ? "cadence_interval" : "retry_exhausted",
      may_invoke_host: false,
      may_write_state: false,
      may_spend_quota: false,
    });
  }

  const candidateState = jsonObject(params.candidate_state);
  if (candidateState?.missing_attempt_gap === true) {
    return makeActionVerdict("hold_unknown_effects", hostCapabilities, {
      reason_code: "persisted_attempt_history_gap",
      may_invoke_host: false,
      may_write_state: false,
      may_spend_quota: false,
    });
  }

  const decision = jsonObject(params.decision);
  let inspection = jsonObject(params.journal_inspection);
  if (inspection === null && jsonObject(params.journal) !== null) {
    const rawJournal = requireJsonObject(params.journal, "Turn journal");
    inspection = interpretTurnJournal({
      schema_version: "loopx_turn_journal_interpretation_request_v0",
      journal: rawJournal,
      goal_id: String(params.goal_id ?? rawJournal.goal_id ?? ""),
      agent_id: String(params.agent_id ?? ""),
      turn_key: String(params.turn_key ?? rawJournal.turn_key ?? ""),
      retry_failed: params.retry_failed === true,
      session_recovery_check:
        (jsonObject(params.session_recovery_check) as never) ?? null,
      source_number_tokens: params.source_number_tokens,
    }) as unknown as JsonObject;
  }

  if (inspection !== null) {
    const recovery = jsonObject(inspection.recovery_decision);
    const recorded = jsonObject(inspection.recorded_effects);
    if (
      inspection.journal_consistent !== true ||
      inspection.goal_matches !== true ||
      inspection.owner_matches !== true ||
      inspection.turn_key_matches !== true
    ) {
      return makeActionVerdict("hold_unknown_effects", hostCapabilities, {
        reason_code: "journal_integrity_rejected",
        may_invoke_host: false,
        may_write_state: false,
        may_spend_quota: false,
      });
    }
    if (recovery?.action === "blocked") {
      const reason = String(recovery.reason || "journal_recovery_blocked");
      if (
        reason === "host_outcome_unknown" ||
        reason === "native_role_attempt_reconciliation_required" ||
        reason === "recovery_phase_unavailable" ||
        reason === "journal_inconsistent"
      ) {
        return makeActionVerdict("hold_unknown_effects", hostCapabilities, {
          reason_code: reason,
          may_invoke_host: false,
          may_write_state: false,
          may_spend_quota: false,
        });
      }
      const retryExhausted =
        reason === "host_retry_budget_exhausted" ||
        reason === "retry_budget_exhausted" ||
        reason === "host_retry_not_available" ||
        reason === "host_failure_not_retryable" ||
        reason === "host_retry_policy_rejected" ||
        reason === "host_retry_contract_invalid";
      return makeActionVerdict("hold_boundary", hostCapabilities, {
        reason_code: reason,
        boundary_kind: retryExhausted ? "retry_exhausted" : "generation",
        may_invoke_host: false,
        may_write_state: false,
        may_spend_quota: false,
      });
    }
    if (recovery?.action === "return_existing") {
      const status = String(inspection.journal_status || "");
      return makeActionVerdict("hold_boundary", hostCapabilities, {
        reason_code: String(recovery.reason || "terminal_result_retained"),
        boundary_kind: status === "committed" ? "generation" : "stop",
        may_invoke_host: false,
        may_write_state: false,
        may_spend_quota: false,
      });
    }
    if (recovery?.action === "continue" && recovery.can_continue === true) {
      if (recovery.reinvoke_host === false) {
        return makeActionVerdict("retry_original_settlement", hostCapabilities, {
          reason_code: String(recovery.reason || "resume_settlement"),
          may_invoke_host: false,
          may_write_state: recorded?.state_written !== true,
          may_spend_quota: recorded?.quota_spent !== true,
          reinvoke_host: false,
          preserves_turn_identity: true,
          extra:
            typeof recovery.resume_from === "string"
              ? { resume_from: recovery.resume_from }
              : {},
        });
      }
      if (decision !== null) {
        const liveEnvelope = resolveDecisionEnvelopeRoute(decision, params);
        if (liveEnvelope?.route === "contract_error") {
          return makeActionVerdict("hold_boundary", hostCapabilities, {
            reason_code: "envelope_contract_error",
            boundary_kind: "stop",
            may_invoke_host: false,
            may_write_state: false,
            may_spend_quota: false,
          });
        }
        const blockingGate = checkLiveDecisionGates(
          decision,
          hostCapabilities,
          params,
        );
        if (blockingGate !== null) return blockingGate;
      }
      return makeActionVerdict("resume_original_turn", hostCapabilities, {
        reason_code: String(recovery.reason || "retry_failed_phase"),
        may_invoke_host: true,
        may_write_state: true,
        may_spend_quota: true,
        reinvoke_host: true,
        preserves_turn_identity: true,
        extra:
          typeof recovery.resume_from === "string"
            ? { resume_from: recovery.resume_from }
            : {},
      });
    }
  }

  if (decision === null) {
    return makeActionVerdict("hold_boundary", hostCapabilities, {
      reason_code: "decision_unavailable",
      boundary_kind: "not_runnable",
      may_invoke_host: false,
      may_write_state: false,
      may_spend_quota: false,
    });
  }

  const settlementProgress = jsonObject(decision.settlement_progress);
  const unsettledRecovery = jsonObject(decision.unsettled_host_turn_recovery);
  if (
    decision.effective_action === EffectiveAction.UNSETTLED_HOST_TURN_RECOVERY ||
    unsettledRecovery !== null
  ) {
    if (settlementProgress?.state === "settled") {
      return makeActionVerdict("hold_boundary", hostCapabilities, {
        reason_code: "turn_already_settled",
        boundary_kind: "generation",
        may_invoke_host: false,
        may_write_state: false,
        may_spend_quota: false,
      });
    }
    if (
      settlementProgress?.state === "writeback_required" ||
      settlementProgress?.state === "spend_required"
    ) {
      return makeActionVerdict("retry_original_settlement", hostCapabilities, {
        reason_code: String(settlementProgress.state),
        may_invoke_host: false,
        may_write_state: settlementProgress.state === "writeback_required",
        may_spend_quota: true,
        reinvoke_host: false,
        preserves_turn_identity: true,
      });
    }
    if (
      unsettledRecovery?.state === "attention_required" ||
      unsettledRecovery?.repair === "execution_loss_closeout"
    ) {
      return makeActionVerdict("hold_unknown_effects", hostCapabilities, {
        reason_code: String(
          unsettledRecovery.reason_code || "unsettled_execution_loss",
        ),
        may_invoke_host: false,
        may_write_state: false,
        may_spend_quota: false,
      });
    }
    if (unsettledRecovery?.state === "recovery_required") {
      const missing = Array.isArray(unsettledRecovery.missing_receipts)
        ? unsettledRecovery.missing_receipts
        : [];
      const spendOnly =
        missing.length === 1 && missing[0] === "quota_spend";
      const repair = String(unsettledRecovery.repair || "lifecycle");
      if (spendOnly || repair === "monitor_poll" || repair === "lifecycle") {
        return makeActionVerdict("retry_original_settlement", hostCapabilities, {
          reason_code: spendOnly
            ? "prior_turn_quota_spend_owed"
            : `prior_turn_${repair}_closeout_required`,
          may_invoke_host: false,
          may_write_state: !spendOnly,
          may_spend_quota: spendOnly,
          reinvoke_host: false,
          preserves_turn_identity: true,
          extra:
            typeof unsettledRecovery.prior_turn_instance_id === "string"
              ? { prior_turn_instance_id: unsettledRecovery.prior_turn_instance_id }
              : {},
        });
      }
      return makeActionVerdict("resume_original_turn", hostCapabilities, {
        reason_code: "prior_turn_recovery_required",
        may_invoke_host: true,
        may_write_state: true,
        may_spend_quota: true,
        reinvoke_host: true,
        preserves_turn_identity: true,
        extra:
          typeof unsettledRecovery.prior_turn_instance_id === "string"
            ? { prior_turn_instance_id: unsettledRecovery.prior_turn_instance_id }
            : {},
      });
    }
  }

  const envelopeRoute = resolveDecisionEnvelopeRoute(decision, params);
  if (envelopeRoute?.route === "contract_error") {
    return makeActionVerdict("hold_boundary", hostCapabilities, {
      reason_code: "envelope_contract_error",
      boundary_kind: "stop",
      may_invoke_host: false,
      may_write_state: false,
      may_spend_quota: false,
      reinvoke_host: false,
      preserves_turn_identity: false,
    });
  }
  if (decisionRequiresUserAction(decision, envelopeRoute)) {
    return makeActionVerdict("hold_boundary", hostCapabilities, {
      reason_code: "user_action_required",
      boundary_kind: "stop",
      may_invoke_host: false,
      may_write_state: false,
      may_spend_quota: false,
    });
  }
  const cooldownGate = checkCadenceCooldownGate(decision, hostCapabilities);
  if (cooldownGate !== null) return cooldownGate;
  if (envelopeRoute?.route === "capability_action_required") {
    return makeActionVerdict("capability_action_required", hostCapabilities, {
      reason_code: String(
        decision.effective_action || EffectiveAction.GOVERNED_CAPABILITY_INTENT,
      ),
      may_invoke_host: false,
      may_write_state: false,
      may_spend_quota: false,
      reinvoke_host: false,
      preserves_turn_identity: false,
      extra:
        envelopeRoute.capabilityAction !== null
          ? { capability_action: envelopeRoute.capabilityAction }
          : {},
    });
  }

  const gateVerdict = checkLiveDecisionGates(decision, hostCapabilities, params);
  if (gateVerdict !== null) return gateVerdict;

  if (decision.should_run !== true) {
    const prep = jsonObject(decision.execution_preparation);
    if (
      prep?.state === "blocked_by_conflict" &&
      typeof prep.reason_code === "string" &&
      prep.reason_code.length > 0
    ) {
      return makeActionVerdict("hold_boundary", hostCapabilities, {
        reason_code: prep.reason_code,
        boundary_kind: "generation",
        may_invoke_host: false,
        may_write_state: false,
        may_spend_quota: false,
      });
    }
    const budgetLimited =
      decision.effective_action === EffectiveAction.QUOTA_SKIP ||
      decision.effective_action === EffectiveAction.THROTTLED_SKIP;
    return makeActionVerdict("hold_boundary", hostCapabilities, {
      reason_code: String(decision.effective_action || "should_run_false"),
      boundary_kind: budgetLimited ? "budget" : "not_runnable",
      may_invoke_host: false,
      may_write_state: false,
      may_spend_quota: false,
    });
  }

  const prep = jsonObject(decision.execution_preparation);
  const readOnlyClaimEligible =
    envelopeRoute?.route === "blocked" &&
    decision.effective_action === EffectiveAction.NORMAL_RUN &&
    prep?.state === "claim_required" &&
    jsonObject(prep.claim)?.host_execution_allowed === true &&
    jsonObject(envelopeRoute.work?.writeback)?.selection_required !== true;

  if (
    envelopeRoute !== null &&
    !readOnlyClaimEligible &&
    envelopeRoute.route !== "ready_for_host" &&
    envelopeRoute.route !== "repair_required" &&
    envelopeRoute.route !== "replan_required"
  ) {
    const turnBindingRequired =
      jsonObject(envelopeRoute.work?.writeback)?.turn_binding_required === true;
    return makeActionVerdict("hold_boundary", hostCapabilities, {
      reason_code:
        envelopeRoute.route === "user_action_required"
          ? "user_action_required"
          : turnBindingRequired
            ? "turn_binding_required"
            : String(decision.effective_action || envelopeRoute.route),
      boundary_kind:
        envelopeRoute.route === "user_action_required" ||
        envelopeRoute.route === "wait"
          ? "stop"
          : "not_runnable",
      may_invoke_host: false,
      may_write_state: false,
      may_spend_quota: false,
      reinvoke_host: false,
      preserves_turn_identity: false,
    });
  }

  if (
    envelopeRoute !== null
      ? envelopeRoute.route === "replan_required"
      : decision.effective_action === EffectiveAction.AUTONOMOUS_REPLAN_REQUIRED
  ) {
    const packet =
      jsonObject(decision.replan_action_packet) ??
      jsonObject(envelopeRoute?.work?.replan_action_packet);
    const obligation =
      typeof packet?.obligation_id === "string" && packet.obligation_id.trim()
        ? packet.obligation_id.trim()
        : null;
    if (obligation === null) {
      return makeActionVerdict("hold_boundary", hostCapabilities, {
        reason_code: "missing_replan_obligation",
        boundary_kind: "not_runnable",
        may_invoke_host: false,
        may_write_state: false,
        may_spend_quota: false,
      });
    }
    const replanAttempts = jsonObject(params.replan_attempts);
    if (replanAttempts !== null) {
      if (
        typeof replanAttempts.obligation === "string" &&
        replanAttempts.obligation !== obligation
      ) {
        return makeActionVerdict("hold_boundary", hostCapabilities, {
          reason_code: "replan_obligation_mismatch",
          boundary_kind: "generation",
          may_invoke_host: false,
          may_write_state: false,
          may_spend_quota: false,
        });
      }
      if (replanAttempts.has_gap === true) {
        return makeActionVerdict("hold_unknown_effects", hostCapabilities, {
          reason_code: "replan_attempt_history_gap",
          may_invoke_host: false,
          may_write_state: false,
          may_spend_quota: false,
        });
      }
      const checks = Array.isArray(replanAttempts.checks)
        ? replanAttempts.checks
        : [];
      const ends = Array.isArray(replanAttempts.ends_ms)
        ? replanAttempts.ends_ms
        : [];
      const nowMs =
        typeof replanAttempts.now_ms === "number" &&
        Number.isFinite(replanAttempts.now_ms)
          ? replanAttempts.now_ms
          : 0;
      if (checks.length !== ends.length) {
        return makeActionVerdict("hold_unknown_effects", hostCapabilities, {
          reason_code: "replan_attempt_bounds_mismatch",
          may_invoke_host: false,
          may_write_state: false,
          may_spend_quota: false,
        });
      }
      if (checks.length > 0) {
        if (!evaluateReplanFollowups) {
          return makeActionVerdict("hold_boundary", hostCapabilities, {
            reason_code: "replan_followup_evaluator_unavailable",
            boundary_kind: "not_runnable",
            may_invoke_host: false,
            may_write_state: false,
            may_spend_quota: false,
          });
        }
        const evaluated = evaluateReplanFollowups({
          decision,
          decision_source_number_tokens: params.decision_source_number_tokens,
          actor: replanAttempts.actor ?? {
            goal_id: decision.goal_id,
            agent_id: decision.agent_id,
          },
          obligation,
          wait_count:
            typeof replanAttempts.wait_count === "number"
              ? replanAttempts.wait_count
              : 1,
          checks,
        });
        if (!evaluated.eligible || evaluated.followups.length !== checks.length) {
          return makeActionVerdict("hold_boundary", hostCapabilities, {
            reason_code: "replan_prior_attempt_retained",
            boundary_kind: "stop",
            may_invoke_host: false,
            may_write_state: false,
            may_spend_quota: false,
          });
        }
        for (let i = 0; i < checks.length; i++) {
          const delay = evaluated.followups[i]?.recheck_after_seconds;
          const endMs = ends[i];
          if (
            typeof delay !== "number" ||
            !Number.isInteger(delay) ||
            delay < 0 ||
            typeof endMs !== "number" ||
            !Number.isFinite(endMs)
          ) {
            if (evaluated.unverified_effects) {
              return makeActionVerdict("hold_unknown_effects", hostCapabilities, {
                reason_code: "replan_prior_effects_unverified",
                may_invoke_host: false,
                may_write_state: false,
                may_spend_quota: false,
              });
            }
            return makeActionVerdict("hold_boundary", hostCapabilities, {
              reason_code: evaluated.basis_unchanged
                ? "replan_basis_unchanged"
                : "replan_prior_attempt_retained",
              boundary_kind: evaluated.basis_unchanged
                ? "replan_basis_unchanged"
                : "stop",
              may_invoke_host: false,
              may_write_state: false,
              may_spend_quota: false,
            });
          }
          const dueMs = Math.trunc(endMs + delay * 1000);
          if (dueMs > nowMs) {
            return makeActionVerdict("hold_boundary", hostCapabilities, {
              reason_code: "replan_backoff_pending",
              boundary_kind: "cadence_interval",
              may_invoke_host: false,
              may_write_state: false,
              may_spend_quota: false,
              extra: { next_eligible_at_ms: dueMs },
            });
          }
        }
      }
      const candidateOperation =
        typeof replanAttempts.candidate_operation === "string" &&
        replanAttempts.candidate_operation.length > 0
          ? replanAttempts.candidate_operation
          : null;
      return makeActionVerdict("replan_on_changed_basis", hostCapabilities, {
        reason_code:
          checks.length > 0
            ? "replan_basis_changed"
            : "initial_replan_obligation",
        may_invoke_host: true,
        may_write_state: true,
        may_spend_quota: true,
        reinvoke_host: true,
        preserves_turn_identity: false,
        extra: {
          replan_obligation_id: obligation,
          ...(candidateOperation !== null
            ? { candidate_operation: candidateOperation }
            : {}),
        },
      });
    }
    return makeActionVerdict("replan_on_changed_basis", hostCapabilities, {
      reason_code: "replan_obligation_due",
      may_invoke_host: true,
      may_write_state: true,
      may_spend_quota: true,
      reinvoke_host: true,
      preserves_turn_identity: false,
      extra: { replan_obligation_id: obligation },
    });
  }

  if (candidateState?.turn_budget_exhausted === true) {
    return makeActionVerdict("hold_boundary", hostCapabilities, {
      reason_code: "turn_budget_exhausted",
      boundary_kind: "budget",
      may_invoke_host: false,
      may_write_state: false,
      may_spend_quota: false,
    });
  }
  if (candidateState?.retry_exhausted === true) {
    return makeActionVerdict("hold_boundary", hostCapabilities, {
      reason_code: "retry_budget_exhausted",
      boundary_kind: "retry_exhausted",
      may_invoke_host: false,
      may_write_state: false,
      may_spend_quota: false,
    });
  }
  if (candidateState?.retained_wait === true) {
    return makeActionVerdict("hold_boundary", hostCapabilities, {
      reason_code: "retained_stop_or_wait",
      boundary_kind: "stop",
      may_invoke_host: false,
      may_write_state: false,
      may_spend_quota: false,
    });
  }
  if (
    params.registered_watch === true &&
    !hostCapabilities.supports_registered_watch_lane
  ) {
    return makeActionVerdict("hold_boundary", hostCapabilities, {
      reason_code: "host_lacks_registered_watch_lane",
      boundary_kind: "not_runnable",
      may_invoke_host: false,
      may_write_state: false,
      may_spend_quota: false,
    });
  }

  const workAction =
    jsonObject(envelopeRoute?.work?.action) ?? jsonObject(decision.action);
  const selected =
    jsonObject(decision.selected_todo) ?? jsonObject(workAction?.selected_todo);
  const normalDeliveryAllowed =
    decision.normal_delivery_allowed === true ||
    workAction?.delivery_allowed === true;
  return makeActionVerdict("admit_new_turn", hostCapabilities, {
    reason_code: String(decision.effective_action || "normal_run"),
    may_invoke_host: true,
    may_write_state: normalDeliveryAllowed,
    may_spend_quota: true,
    reinvoke_host: true,
    preserves_turn_identity: false,
    extra:
      typeof selected?.todo_id === "string" && selected.todo_id.length > 0
        ? { selected_todo_id: selected.todo_id }
        : {},
  });
}
