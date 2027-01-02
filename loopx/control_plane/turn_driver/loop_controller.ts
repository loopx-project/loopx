/** Receipt qualification and ordered next-work decisions. Journal recovery is
 * composed, not replaced: neither decision dispatches a host or settles a Turn. */
import { repeatableTurnStart, turnStartHookMutation } from "../capability_hooks.ts";
import { isDeepStrictEqual } from "node:util";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { settlementIdentityFromPlan } from "../effect_program.ts";
import {isKnownReadyLeasePreparation} from "../work_items/execution_preparation.ts";
import { jsonObject, type JsonObject } from "../runtime_decode.ts";
import { COMPLETE_TURN_DECISION_VERSION, completePlanningFacts,
  turnEnvelopeRoute as typedTurnRoute } from "../quota/turn_envelope.ts";
import { isQuotaExhaustedHostFailure, quotaCooldownSeconds, replanFollowup, taskStopWindow } from "../quota/run_decision.ts";
import { requireAgentCadenceReadback } from "../quota/automation_cadence.ts";
import { EffectiveAction } from "../quota/effective_action.generated.ts";
import { stripPythonWhitespace } from "../coordination/todo_agents.ts";
import { pythonFieldText } from "../todos/read_codec.ts";
import { reviewedPathTodos } from "../work_items/replan_context.ts";
import { interpretTurnJournal } from "./turn_journal.ts";
import {
  interruptedInvocation, interruptedInvocationEffects, interruptedTaskValidation, interruptedTurnSpend, interruptedTurnWrite,
  interruptedSchedulerRead,
  matchesOriginalTask, pendingReviewWrite, preparedSpend, preparedWriteback, selectedOriginalTask, unresolvedHostStart, unstartedHost,
} from "./turn_journal_effect_readback.ts";
import {
  blockedNoSpendWriteback, completionOutcome, ControllerTypeError, isUnspentAttempt, isValidatedWork,
  materialEffect, qualifyTurnResult, requireThat,
} from "./turn_result.ts";
import { hostFailureRecordRequest, hostFailureRetryCheck, normalizeHostFailure } from "./host_failure.ts";
import { taskValidationFailure } from "./task_validation_failure.ts";
import { TURN_CONTROLLER_CONTRACT, TURN_RESULT_KINDS,
  type LoopXTurnRouteValue, type LoopDispositionValue } from "./turn_contract_generated.ts";

const object = (value: unknown): JsonObject => jsonObject(value) ?? {};
const text = (value: unknown): string => pythonFieldText({value}, "value");
const repr = (value: unknown): string => text([value]).slice(1, -1);
const has = (value: JsonObject, key: string): boolean => Object.hasOwn(value, key);
type Lineage = Record<"goal_id" | "agent_id" | "todo_id", string>;
function lineage(value: unknown): Lineage {
  const raw = object(value);
  return {goal_id: text(raw.goal_id), agent_id: text(raw.agent_id), todo_id: text(raw.todo_id)};
}

// Retain the public TS name while sharing the current driver/envelope owner.
export { typedTurnRoute };

function decisionLineage(decision: JsonObject): Lineage {
  const orchestration = object(decision.task_orchestration_contract);
  const primary = stripPythonWhitespace(text(orchestration.primary_todo_id));
  const todo = orchestration.schema_version === "task_orchestration_contract_v2"
    && orchestration.mode === "adaptive" && primary
    ? primary : text(object(object(decision.action).selected_todo).todo_id);
  return {...lineage(decision), todo_id: todo};
}

export function qualifyExecution(value: unknown, integers: JsonObject = {}, requestIdentity?: unknown): JsonObject {
  const execution = object(value);
  const {kind, receipt, material} = qualifyTurnResult(execution, repr);
  const identity = object(receipt.lineage);
  if (requestIdentity != null) {
    const decoded = settlementIdentityFromPlan({settlement_plan: {identity: requestIdentity}});
    const expected = decoded.value;
    requireThat(expected?.binding_kind === "request" && Object.keys(identity).length === 4
      && identity.goal_id === expected.goal_id && identity.agent_id === expected.agent_id
      && identity.todo_id === "" && identity.request_binding_id === expected.binding_id
      && receipt.settlement_effect_id === expected.effect_id,
    "validated receipt does not match its original request identity");
  } else {
    requireThat(text(identity.goal_id) && text(identity.agent_id) && text(identity.todo_id),
      "validated turn receipt is missing goal/agent/todo lineage");
  }
  const turnKey = text(receipt.turn_key);
  requireThat(turnKey, "validated turn receipt is missing turn_key");
  let effect = text(receipt.settlement_effect_id) || null;
  let failure: JsonObject | null = null;
  if (has(execution, "host_failure")) {
    requireThat(kind === "host_failure", "only a host_failure receipt may carry host failure metadata");
    failure = normalizeHostFailure(execution.host_failure, integers.failure_attempt as string | null | undefined);
  }
  if (material) effect = materialEffect(execution, effect, text);
  const completion = kind === "validated_completion"
    ? completionOutcome(object(execution.todo_completion), text(identity.todo_id), text) : object(execution.todo_completion);
  const taskFailure = kind === "validation_failed" && has(execution, "validation_stage")
    ? taskValidationFailure({result_kind: kind, status: execution.status, receipt,
      validation: execution.validation, validation_stage: execution.validation_stage}).failure : null;
  return {schema_version: "loop_validated_turn_receipt_v0", result_kind: kind, status: text(receipt.status),
    lineage: {...lineage(identity), ...(text(identity.request_binding_id)
      ? {request_binding_id: identity.request_binding_id} : {})}, turn_key: turnKey, settlement_effect_id: effect,
    ...(failure ? {host_failure: failure} : {}), ...(taskFailure ? {task_failure: taskFailure} : {}),
    ...(Object.keys(completion).length ? {todo_completion: completion} : {})};
}

/** Qualify one chronological attempt chain, including alternating choices.
 * A replay is evidence for its original slot once. Never count it twice. */
function progressHistory(params: JsonObject): JsonObject {
  const bounds = budget(params.budget);
  const runs = params.executions;
  requireThat(bounds && Array.isArray(runs) && runs.length > 0 && BigInt(runs.length) === bounds.completed_turns,
    "progress history requires an execution for each completed Turn");
  const ids = params.todo_ids === undefined ? [bounds.lineage.todo_id] : params.todo_ids;
  requireThat(Array.isArray(ids) && ids.length <= runs.length && ids.every(id => typeof id === "string" && id),
    "progress history requires bound Todo identities");
  const allowed = new Set(ids);
  const latest = new Map<string, JsonObject>();
  const turns = new Set<string>(), effects = new Set<string>();
  let incomplete = 0, waits = 0, stopWindow: JsonObject | undefined;
  let finalTodo = "";
  for (const [index, value] of runs.entries()) {
    const run = object(value);
    const interrupted = !has(run, "receipt");
    if (interrupted || isUnspentAttempt(run) || run.result_kind === "validation_failed" || run.result_kind === "host_failure") {
      // One fresh reconciliation per rejection streak. A second malformed
      // response without intervening work must not fund an endless chain.
      if (run.result_kind === "validation_failed" && index > 0)
        requireThat(object(runs[index - 1]).result_kind !== run.result_kind, "consecutive contract failures");
      // Keep a non-progress attempt in its slot. Only a later, independent
      // receipt can earn progress after the scheduler opens another window.
      const key = text(interrupted ? run.resume_turn_key : object(run.receipt).turn_key);
      const final = index === runs.length - 1;
      const proof = object(final ? params.stop_observation : object(params.closed_windows)[key]);
      const effect = text(object(proof.identity).effect_id), todo = bounds.lineage.todo_id;
      requireThat(ids.length === 1 && allowed.has(todo) && !turns.has(key) && !!effect && !effects.has(effect)
        && proof.bound_todo === todo && (interrupted ? interruptedBoundAttempt(run, bounds.lineage, proof, todo)
          : closedBoundWindow(run, bounds.lineage, proof)),
      "a non-progress attempt needs its original task journal");
      if (final) return {requires_window: true};
      incomplete = waits = 0;
      turns.add(key);
      effects.add(effect);
      continue;
    }
    const receipt = qualifyExecution(run);
    const source = lineage(receipt.lineage);
    requireThat(source.goal_id === bounds.lineage.goal_id && source.agent_id === bounds.lineage.agent_id
      && allowed.has(source.todo_id), "progress history requires receipts for bound Todos");
    const key = text(receipt.turn_key), effect = text(receipt.settlement_effect_id);
    requireThat(!turns.has(key), "progress history cannot reuse a Turn");
    turns.add(key);
    const repair = receipt.result_kind === "repair_required";
    if (repair || receipt.result_kind === "wait" || receipt.result_kind === "user_action_required") {
      // A committed repair needs a fresh task window. Stops retain their own receipt.
      const final = index === runs.length - 1;
      const proof = object(final ? params.stop_observation : object(params.closed_windows)[key]);
      requireThat(repair
        ? ids.length === 1 && closedBoundWindow(run, bounds.lineage, proof)
        : originalScheduledExecution(run, bounds.lineage) && unspentStop(run, proof)
          && (final || (ids.length === 1 && closedTaskWindow(run, proof))),
      "only a verified stop may close a task window");
      if (final && repair) return {requires_window: true};
      // Count only matching journal-backed waits. Model output errors and
      // ordinary dependencies must never extend one another's streak.
      const waiting = receipt.result_kind === "wait";
      const reason = proof.incomplete_result;
      incomplete = waiting && (reason === true || typeof reason === "string") ? incomplete + 1 : 0;
      waits = waiting && !incomplete && ids.length === 1 && proof.delivered_live_steer !== true
        && closedTaskWindow(run, proof) ? waits + 1 : 0;
      if (final) stopWindow = taskStopWindow(receipt.result_kind, proof, incomplete, waits);
    } else {
      incomplete = waits = 0;
      requireThat((receipt.result_kind === "validated_progress" || receipt.result_kind === "replan_required")
        && receipt.status === "committed" && run.status === "committed"
        && (!has(run, "ok") || run.ok === true) && (!has(run, "dry_run") || run.dry_run === false)
        && (!has(run, "quota_slot_spend_count") || run.quota_slot_spend_count === 1),
        "progress history requires committed progress or replan evidence");
    }
    if (effect) {
      requireThat(!effects.has(effect), "progress history cannot reuse a settlement");
      effects.add(effect);
    }
    finalTodo = source.todo_id;
    latest.set(finalTodo, receipt);
  }
  requireThat(latest.size === ids.length && finalTodo === bounds.lineage.todo_id,
    "progress history must cover every Todo and end on the requested lineage");
  const exhausted = latest.get(finalTodo)?.status === "committed" && bounds.completed_turns === bounds.max_turns;
  const requires_decision = [...latest].filter(([, r]) => r.result_kind === "replan_required").map(([id]) => id);
  return {latest: [...latest.values()], exhausted, ...(requires_decision.length && {requires_decision}),
    ...(stopWindow && {stop_window: stopWindow})};
}

interface Rule {id: string; when: Record<string, readonly (string | boolean)[]>;
  check?: string; disposition?: string; reason?: string | Record<string, string>; lineage?: string; extra?: string}
type Budget = {lineage: Lineage; max_turns: bigint; completed_turns: bigint};
function budget(value: unknown): Budget | null {
  if (value == null) return null;
  const raw = object(value);
  // Python's public value object admits arbitrary integers. Decimal transport
  // preserves their exact comparison instead of rounding at the JSON bridge.
  const integer = (v: unknown): bigint => {
    requireThat(typeof v === "string" && /^-?\d+$/.test(v), "invalid bounded turn budget transport");
    return BigInt(v);
  };
  const maximum = integer(raw.max_turns);
  const completed = integer(raw.completed_turns);
  requireThat(maximum > 0n, "bounded turn budget max_turns must be > 0");
  requireThat(completed >= 0n, "bounded turn budget completed_turns must be >= 0");
  requireThat(completed <= maximum, "bounded turn budget completed_turns must be <= max_turns");
  const identity = lineage(raw.lineage);
  requireThat(identity.goal_id && identity.agent_id && identity.todo_id,
    "bounded turn budget is missing goal/agent/todo lineage");
  return {lineage: identity, max_turns: maximum, completed_turns: completed};
}

/** Lazy rows retain validation precedence. In particular capability/user/terminal
 * returns never require a later progress budget or host retry policy. */
export function decideLoopDisposition(params: JsonObject): JsonObject {
  const receipt = params.receipt == null ? null : object(params.receipt);
  let decision = object(params.decision);
  let route: LoopXTurnRouteValue = "contract_error";
  let chosen: Lineage = lineage({});
  let effective = {...chosen};
  let retryState = "not_applicable";
  let bounded: Budget | null = null;
  const kind = receipt ? text(receipt.result_kind) : "absent";
  const receiptLineage = lineage(receipt?.lineage);
  let failure = object(receipt?.host_failure);
  const completion = object(receipt?.todo_completion);
  const projectRoute = (): LoopDispositionValue => {
    const projected = TURN_CONTROLLER_CONTRACT.route_projection[route];
    requireThat(projected !== null, "quota decision failed the shared envelope contract (schema or signature hashes)");
    return projected;
  };
  const fact = (name: string): string | boolean => {
    switch (name) {
      case "receipt_present": return receipt !== null;
      case "receipt_kind": return kind;
      case "route": return route;
      case "validation_recovery": return text(object(receipt?.task_failure).recovery_kind) || "absent";
      case "terminal_action": return decision.effective_action === EffectiveAction.TERMINAL_NO_FOLLOWUP;
      case "completion": return kind === "validated_completion" ? text(completion.continuation) : "not_applicable";
      case "host_failure_present": return Object.keys(failure).length > 0;
      case "retry_state": return retryState;
      case "budget_state": return kind !== "validated_progress" ? "not_applicable"
        : bounded === null ? "absent" : bounded.completed_turns >= bounded.max_turns ? "exhausted" : "available";
      default: throw new EffectRuntimeRequestError(`unsupported controller partition: ${name}`);
    }
  };
  const check = (name: string): void => {
    switch (name) {
      case "envelope":
        if (decision.schema_version === COMPLETE_TURN_DECISION_VERSION || has(decision, "contract_binding")) {
          const checked = completePlanningFacts({payload: decision,
            source_number_tokens: params.decision_source_number_tokens});
          decision = {...object(checked.work), goal_id: checked.goal_id, agent_id: checked.agent_id};
          route = checked.route as LoopXTurnRouteValue;
        } else route = typedTurnRoute(decision, jsonObject(params.historical_route_text) ?? undefined);
        requireThat(route !== "contract_error", "quota decision failed the shared envelope contract (schema or signature hashes)");
        if (object(decision.user).action_required === true) route = "user_action_required";
        break;
      case "decision_actor":
        chosen = decisionLineage(decision);
        requireThat(chosen.goal_id && chosen.agent_id, "fresh quota decision is missing goal/agent lineage");
        effective = {...chosen}; break;
      case "receipt_binding":
        requireThat(text(params.predecessor_turn_key), "stale_receipt: continuation is missing predecessor_turn_key; cannot prove causal succession from the receipt");
        requireThat(text(params.predecessor_turn_key) === receipt?.turn_key,
          `stale_receipt: fresh decision predecessor_turn_key ('${text(params.predecessor_turn_key)}') does not match the receipt turn_key ('${text(receipt?.turn_key)}')`);
        for (const key of ["goal_id", "agent_id"] as const)
          requireThat(receiptLineage[key] === chosen[key],
            `stale_receipt: receipt lineage does not match the fresh decision on ${key} (receipt='${receiptLineage[key]}', decision='${chosen[key]}')`);
        break;
      case "initial_terminal":
        requireThat(decision.state === EffectiveAction.TERMINAL_NO_FOLLOWUP, "terminal no-follow-up requires fresh Goal frontier state"); break;
      case "initial_todo":
        requireThat(chosen.todo_id || ["wait", "user_action_required"].includes(projectRoute()),
          "executable quota decision is missing selected Todo lineage"); break;
      case "completion_terminal":
        requireThat(decision.effective_action === EffectiveAction.TERMINAL_NO_FOLLOWUP && decision.state === EffectiveAction.TERMINAL_NO_FOLLOWUP,
          "no_followup completion requires fresh terminal Goal frontier evidence"); break;
      case "completion_todo":
        requireThat(chosen.todo_id, "Todo completion continuation requires a fresh selected Todo");
        if (fact("completion") === "successor")
          requireThat(Array.isArray(completion.successor_todo_ids) && completion.successor_todo_ids.includes(chosen.todo_id),
            "stale_receipt: fresh decision is not a declared completion successor");
        else if (fact("completion") === "active_goal") requireThat(chosen.todo_id !== receiptLineage.todo_id,
          "stale_receipt: active Goal continuation reselected the completed Todo");
        break;
      case "receipt_todo":
        if (chosen.todo_id) requireThat(chosen.todo_id === receiptLineage.todo_id,
          `stale_receipt: receipt Todo does not match the fresh decision (receipt='${receiptLineage.todo_id}', decision='${chosen.todo_id}')`);
        else {
          requireThat(kind !== "validated_progress" || ["user_action_required", "wait"].includes(route),
            "receipt-backed executable decision is missing selected Todo lineage");
          effective.todo_id = receiptLineage.todo_id;
        }
        break;
      case "progress_budget":
        requireThat(params.budget != null, "validated progress cannot continue without a proven bounded turn budget");
        bounded = budget(params.budget);
        for (const key of ["goal_id", "agent_id", "todo_id"] as const)
          requireThat(bounded?.lineage[key] === effective[key],
            `stale_budget: budget lineage does not match the fresh decision on ${key} (budget='${bounded?.lineage[key]}', decision='${effective[key]}')`);
        break;
      case "host_retry": {
        const normalized = normalizeHostFailure(failure,
          object(params.integer_facts).failure_attempt as string | null | undefined);
        failure = normalized;
        retryState = normalized.retryable === true
          ? Number(normalized.attempt) < Number(object(normalized.retry).max_attempts) ? "available" : "exhausted"
          : "not_retryable";
        break;
      }
      default: throw new EffectRuntimeRequestError(`unsupported controller check: ${name}`);
    }
  };
  for (const rule of TURN_CONTROLLER_CONTRACT.rules as readonly Rule[]) {
    if (!Object.entries(rule.when).every(([name, values]) => values.includes(fact(name)))) continue;
    if (rule.check) { check(rule.check); continue; }
    const disposition = rule.disposition === "project_route" ? projectRoute() : rule.disposition;
    if (params.operation === "progress_continuation") {
      // The receipt and its fresh Quota decision have passed the same ordered
      // checks as a normal Turn. A settled review must retain this exact task.
      if (receipt?.status !== "committed") return {eligible: false};
      const source = object(params.decision);
      const selected = object(source.selected_todo ?? object(source.action).selected_todo);
      const prep = object(params.preparation);
      let next = disposition;
      if (kind === "replan_required") {
        const bounds = budget(params.budget);
        if (!bounds || bounds.completed_turns >= bounds.max_turns || !isDeepStrictEqual(bounds.lineage, receiptLineage)
            || next !== "replan" || selected.todo_id !== receiptLineage.todo_id
            || (selected.claimed_by != null && selected.claimed_by !== receiptLineage.agent_id)
            || chosen.todo_id !== receiptLineage.todo_id) return {eligible: false};
        next = projectRoute();
      } else if (kind !== "validated_progress") return {eligible: false};
      return {eligible: next === "run_now" || (next === "wait" && source.effective_action === EffectiveAction.NORMAL_RUN
        && (source.should_run === true || source.decision === "run") && prep.goal_id === receiptLineage.goal_id
        && prep.agent_id === receiptLineage.agent_id && prep.todo_id === receiptLineage.todo_id)};
    }
    const reasons = rule.reason;
    const reason = typeof reasons === "string" ? reasons : reasons?.[String(disposition)] ?? reasons?.default;
    requireThat(typeof reason === "string", `controller rule ${rule.id} has no reason for ${disposition}`);
    const result: JsonObject = {schema_version: "loop_turn_loop_disposition_v0", disposition,
      reason: reason.replaceAll("{failure_kind}", text(failure.kind) || "None").replaceAll("{receipt_kind}", kind),
      spends_quota: false, launches_host: false, writes_state: false,
      lineage: rule.lineage === "receipt" ? receiptLineage : rule.lineage === "decision" ? chosen : effective};
    if (disposition === "replan") result.replan_continuation = {
      requires_bounded_delta: true, delta_kinds: ["todo_delta", "vision_delta"],
      stale_todo_rerun_allowed: false, fresh_envelope_required: true};
    else if (rule.extra === "capability") result.capability_action = object(object(decision.action).capability_intent);
    else if (rule.extra === "iteration_stop") Object.assign(result,
      {stop_scope: "iteration", goal_terminal: false, continuation_required: false});
    else if (rule.extra === "retry") {
      const retry = object(failure.retry);
      result.retry_continuation = {same_turn: true, retry_failed_turn: true, strategy: retry.strategy,
        retry_after_seconds: retry.backoff_seconds, attempt: failure.attempt, max_attempts: retry.max_attempts,
        fresh_envelope_required: true, model_fallback_allowed: false};
    }
    return result;
  }
  throw new EffectRuntimeRequestError("controller contract has no disposition for the qualified inputs");
}

function positive(value: unknown, field: string, exact?: unknown): number | string {
  if (exact === undefined) {
    requireThat(typeof value === "number" && Number.isInteger(value) && value >= 1, `${field} must be a positive integer`);
    return value;
  }
  requireThat(typeof exact === "string" && /^\d+$/.test(exact) && BigInt(exact) >= 1n
    && Number(exact) === value, `${field} must be a positive integer`);
  return BigInt(exact) > BigInt(Number.MAX_SAFE_INTEGER) ? exact : Number(exact);
}

export function decideManagedStep(params: JsonObject): JsonObject {
  const journal = object(params.journal);
  requireThat(journal.status === "failed", "managed step requires a failed Turn journal");
  requireThat(text(journal.result_kind) === "host_failure", "managed step requires a typed host failure Turn");
  const integers = object(params.integer_facts);
  const attempt = positive(journal.host_attempt_count, "Turn journal host_attempt_count", integers.host_attempt_count);
  const failure = normalizeHostFailure(journal.host_failure, integers.failure_attempt as string | null | undefined);
  const retry = object(failure.retry);
  const maxAttempts = failure.retryable === true ? positive(retry.max_attempts, "Turn journal retry max_attempts") : null;
  for (const [name, authority, message] of [
    ["observed_attempt", attempt, "observed_attempt disagrees with the Turn journal attempt authority"],
    ["observed_max_attempts", maxAttempts, "observed_max_attempts disagrees with the Turn journal retry policy"],
  ] as const) {
    if (params[name] != null) {
      const observation = positive(params[name], name, integers[name]);
      requireThat(authority === null || observation === authority, message);
    }
  }
  requireThat(text(journal.turn_key) === params.turn_key, "Turn journal turn_key does not match the requested Turn");
  requireThat(failure.retryable === true, `host failure ${failure.kind} is not retryable; repair instead`);
  // normalizeHostFailure already proved the exact integer; the decimal form is
  // retained above the JSON safe range for equality and Python readback.
  requireThat(attempt === failure.attempt, "Turn journal host_failure attempt disagrees with host_attempt_count");
  if (!jsonObject(journal.plan)) throw new ControllerTypeError("Turn journal has no stored plan to reconcile");
  const transaction = object(object(journal.plan).transaction);
  requireThat(text(journal.turn_key) && text(transaction.turn_key) === text(journal.turn_key),
    "Turn journal turn_key does not match its stored transaction");
  if (!jsonObject(journal.receipt)) throw new ControllerTypeError("Turn journal has no validated receipt to reconcile");
  const receipt = object(journal.receipt);
  requireThat(receipt.schema_version === "loopx_turn_receipt_validation_v0", "Turn journal receipt has an unsupported schema");
  requireThat(receipt.ok === true, "Turn journal receipt is not a validated receipt");
  // Qualify persisted receipt fields directly. No execution-shaped object or
  // caller-invented effects stand in for the original journal.
  requireThat((TURN_RESULT_KINDS as readonly unknown[]).includes(receipt.result_kind),
    `validated turn receipt has unsupported result_kind ${repr(receipt.result_kind)}`);
  requireThat(!isValidatedWork(receipt.result_kind),
    `material result ${text(receipt.result_kind)} requires a fully committed Turn execution and receipt`);
  requireThat(receipt.result_kind === "host_failure", "only a host_failure receipt may carry host failure metadata");
  const identity = lineage(receipt.lineage);
  requireThat(identity.goal_id && identity.agent_id && identity.todo_id,
    "validated turn receipt is missing goal/agent/todo lineage");
  requireThat(text(receipt.turn_key), "validated turn receipt is missing turn_key");
  requireThat(identity.goal_id === params.goal_id && identity.agent_id === params.agent_id,
    "Turn journal lineage does not match the requested goal/agent");
  const inspection = interpretTurnJournal({schema_version: "loopx_turn_journal_interpretation_request_v0",
    journal, goal_id: text(params.goal_id), agent_id: text(params.agent_id), turn_key: text(params.turn_key),
    source_number_tokens: params.source_number_tokens});
  requireThat(inspection.journal_consistent, `Turn journal replay is blocked: ${inspection.violations.join(", ")}`);
  const decision = object(params.decision);
  for (const key of ["goal_id", "agent_id"])
    requireThat(!text(decision[key]) || text(decision[key]) === params[key], `fresh decision ${key} does not match the managed step`);
  const disposition = decideLoopDisposition({receipt: {...receipt, lineage: identity, host_failure: journal.host_failure}, decision,
    integer_facts: integers, historical_route_text: params.historical_route_text,
    decision_source_number_tokens: params.decision_source_number_tokens,
    predecessor_turn_key: params.predecessor_turn_key == null ? params.turn_key : params.predecessor_turn_key});
  const result: JsonObject = {schema_version: "loopx_turn_managed_step_v0", disposition: disposition.disposition,
    reason: disposition.reason, turn_key: params.turn_key, attempt};
  for (const key of ["lineage", "stop_scope", "goal_terminal", "continuation_required", "successor_todo_ids",
    "capability_action", "capability_action_required", "user_action", "retry_continuation"])
    if (has(disposition, key)) result[key] = disposition[key];
  if (jsonObject(disposition.retry_continuation)) result.max_attempts = object(disposition.retry_continuation).max_attempts;
  return result;
}

/** An automatic wake is a new Quota evaluation, never a replay of a stopped
 * attempt. Only a pending replan may be reconsidered. A spent or waiting
 * choice can only narrow the next selection to its independent siblings. */
function scheduledFollowup(params: JsonObject): JsonObject {
  const decision = object(params.decision);
  const fresh = completePlanningFacts({payload: decision, source_number_tokens: params.decision_source_number_tokens});
  const actor = object(params.actor);
  const hint = object(decision.scheduler_hint);
  const context = object(hint.execution_context);
  const cadence = object(decision.automation_cadence_readback);
  if (!fresh.agent_id || fresh.agent_id !== actor.agent_id || !fresh.goal_id || fresh.goal_id !== actor.goal_id
      || decision.should_run !== true || decision.requires_user_action === true || decision.action_required === true
      || object(decision.user).action_required === true
      || hint.action !== "run_now" || context.valid !== true || context.scheduler_owner !== "outer_controller"
      || object(cadence.eligibility).eligible_now === false) return {};
  // A single integrity check covers this snapshot. Every receipt still has
  // to prove its own selection or its position in the same replan obligation.
  if (!Array.isArray(params.checks)) return {};
  // Review slots include cooldowns and waits. Only verified host failures
  // consume the retry budget carried between pages of this obligation.
  const count = params.host_failure_count ?? 0;
  if (typeof count !== "number" || !Number.isSafeInteger(count) || count < 0) return {};
  const history = {host_failure_count: count};
  const followups = params.checks.map((candidate, index) =>
    scheduledReceipt(object(candidate), decision, fresh, actor, params.obligation, params.pending_delegation,
      typeof params.wait_count === "number" ? params.wait_count + index : null, history));
  return params.obligation ? {followups, ...history} : {followups};
}

/** Bind a settled replay to the original host invocation. An ambiguous
 * dispatch leaves only its inspection, never a fabricated failed receipt. */
function repairedInvocation(
  run: JsonObject, original: JsonObject, actor: JsonObject, task?: JsonObject,
): boolean {
  const receipt = object(run.receipt), effects = object(original.effects);
  if (run.replayed !== true || run.dry_run !== false || run.execution_mode !== "isolated-headless"
      || run.status !== "committed" || run.ok !== true || receipt.status !== run.status
      || run.schema_version !== "loopx_turn_execution_v0" || run.schema_version !== original.schema_version
      || receipt.ok !== true || receipt.result_kind !== run.result_kind
      || receipt.schema_version !== "loopx_turn_receipt_validation_v0"
      || object(run.effects).host_invoked !== false || object(run.effects).state_written !== false
      || object(run.effects).quota_spent !== false || object(run.effects).scheduler_acknowledged !== false
      || original.ok !== false || !text(receipt.turn_key) || original.resume_turn_key !== receipt.turn_key) return false;
  // Selection precedes execution. Its host invocation and any interval reservation
  // survive even when the following settlement lost its response.
  const selected = has(original, "agent_selection");
  if (selected && (run.result_kind !== "validated_progress"
      || !selectedOriginalTask(object(receipt.lineage).todo_id, original))) return false;
  if (original.status === "failed") {
    const failure = object(original.receipt), written = original.result_kind === "quota_spend_failed";
    return originalScheduledExecution(original, actor, false)
      && (written || original.result_kind === "writeback_failed")
      && failure.failed_phase === (written ? "quota_spend" : "durable_writeback")
      && (effects.state_written === written || (selected && effects.state_written === true))
      && effects.quota_spent === false && effects.scheduler_acknowledged === false
      && original.quota_slot_spend_count === 0 && failure.turn_key === receipt.turn_key
      && failure.settlement_effect_id === receipt.settlement_effect_id
      && isDeepStrictEqual(failure.lineage, receipt.lineage);
  }
  // Only a committed replay of the same automatic single task can substitute
  // for a missing post-repair event. Other recovery callers have no such proof.
  if (task?.automatic === true && run.result_kind === "validated_progress" && interruptedTaskValidation(original)) {
    const request = object(task.request);
    return !has(request, "advancement_choices") && !has(task, "agent_selection")
      && !!text(actor.todo_id) && request.todo_id === actor.todo_id;
  }
  const observed = object(original.journal_observation);
  if (interruptedTurnWrite(original, observed) || interruptedTurnSpend(original, observed)) {
    const lineage = object(receipt.lineage);
    return run.result_kind === "validated_progress" ? !!text(lineage.todo_id)
      : run.result_kind === "replan_required" && !!text(lineage.replan_obligation_id);
  }
  const prepared = preparedSpend(observed) || preparedWriteback(observed);
  return interruptedInvocation(original)
    && effects.host_invoked === (selected ? true : null)
    && (effects.state_written === null || (effects.state_written === true
      && (selected || (prepared && turnStartHookMutation(original, true) === true))))
    && effects.quota_spent === null && effects.scheduler_acknowledged === null
    && observed.scope === "original_turn" && observed.status === "observed"
    && (prepared || interruptedSchedulerRead(original));
}

function reviewedWork(params: JsonObject): JsonObject {
  const run = object(params.execution), actor = object(params.actor), row = object(params.row);
  const receipt = object(run.receipt), origin = object(receipt.lineage);
  const source = object(row._source_facts), binding = object(source.settlement_identity);
  const bound = has(params, "interrupted") ? repairedInvocation(run, object(params.interrupted), actor)
    : originalScheduledExecution(run, actor);
  if (!bound || run.status !== "committed" ||
      run.result_kind !== "replan_required" || run.quota_slot_spend_count !== 1 ||
      origin.todo_id !== "" || !origin.replan_obligation_id ||
      origin.replan_obligation_id !== binding.replan_obligation_id ||
      binding.binding_kind !== "autonomous_replan" || binding.turn_instance_id !== params.turn_instance_id ||
      row.goal_id !== origin.goal_id || row.agent_id !== origin.agent_id ||
      binding.effect_id !== receipt.settlement_effect_id) return {todo_ids: []};
  materialEffect(run, text(binding.effect_id), text);
  return {todo_ids: reviewedPathTodos(row, text(params.context))};
}

function originalScheduledExecution(result: JsonObject, actor: JsonObject, expectedOk = true): boolean {
  const receipt = object(result.receipt), origin = object(receipt.lineage);
  const effects = object(result.effects);
  return !(result.schema_version !== "loopx_turn_execution_v0" || result.ok !== expectedOk || result.dry_run !== false
      || result.replayed !== false || result.execution_mode !== "isolated-headless"
      || receipt.schema_version !== "loopx_turn_receipt_validation_v0" || receipt.ok !== true
      || !text(receipt.turn_key) || result.result_kind !== receipt.result_kind || result.status !== receipt.status
      || origin.agent_id !== actor.agent_id || origin.goal_id !== actor.goal_id || effects.host_invoked !== true);
}

/** Both the Chat receipt and the original journal must prove that the
 * bound task or review left no writeback, debit or scheduler effect. */
function unspentBinding(result: JsonObject, evidence: unknown) {
  return unspentReceiptBinding(object(result.receipt), object(evidence), result.status, result.result_kind);
}

function unspentReceiptBinding(receipt: JsonObject, observed: JsonObject, status: unknown, kind: unknown) {
  const inspection = object(observed.inspection), recorded = object(inspection.recorded_effects);
  const source = object(receipt.lineage);
  const binding = settlementIdentityFromPlan({settlement_plan: {identity: observed.identity}}).value;
  return inspection.schema_version === "loopx_turn_journal_inspection_v1"
    && inspection.journal_consistent === true && inspection.replay_legal === true
    && inspection.journal_status === status && inspection.turn_key_matches === true
    && inspection.goal_matches === true && inspection.owner_matches === true
    && (recorded.host_invoked === true || (kind === "host_failure" && recorded.host_invoked === null))
    && recorded.state_written === false
    && recorded.quota_spent === false && recorded.scheduler_acknowledged === false
    && isDeepStrictEqual(observed.receipt, receipt) && observed.turn_key === receipt.turn_key
    && binding != null && binding.goal_id === source.goal_id && binding.agent_id === source.agent_id
    && binding.effect_id === receipt.settlement_effect_id && binding.turn_instance_id === observed.request_instance
    ? binding : null;
}

function unspentStateWritten(result: JsonObject): boolean {
  const effects = object(result.effects);
  return effects.state_written === false
    || (effects.state_written === true && turnStartHookMutation(result) === true);
}

function hookStoppedBeforeWriteback(result: JsonObject, evidence: unknown): boolean {
  if (!turnStartHookMutation(result)) return false;
  const binding = unspentBinding(result, evidence);
  const lineage = object(object(result.receipt).lineage);
  if (binding?.binding_kind === "autonomous_replan") {
    return lineage.todo_id === "" && binding.replan_obligation_id === lineage.replan_obligation_id;
  }
  if (binding?.binding_kind === "todo") {
    return binding.todo_id === lineage.todo_id;
  }
  return false;
}

function stoppedBeforeWriteback(result: JsonObject, evidence: unknown): boolean {
  const binding = unspentBinding(result, evidence);
  return binding?.binding_kind === "todo" && binding.todo_id === object(object(result.receipt).lineage).todo_id
    && object(result.agent_selection).host_invoked === true
    && object(result.agent_selection).todo_id === binding.todo_id
    && turnStartHookMutation(result) !== null;
}

function nextTaskWindow(decision: JsonObject, actor: JsonObject, proof: JsonObject, waiting = false, minSeconds = 0): number | null {
  if (typeof proof.stop !== "string" || !proof.stop.includes("T")) return null;
  const ended = Date.parse(proof.stop);
  if (!Number.isFinite(ended)) return null;
  try {
    const cadence = requireAgentCadenceReadback(decision.automation_cadence_readback, actor);
    const state = object(cadence.eligibility).state;
    if (state === "eligible" && Number(cadence.min_interval_minutes) > 0) {
      return ended + Math.max(minSeconds, Number(cadence.min_interval_minutes) * 60) * 1000;
    }
    // Confirmed steering can replace only the host poll for a verified wait.
    // The original journal, fresh nomination and configured cadence still apply.
    const interval = proof.poll_interval_ms;
    if (state === "unconfigured" && cadence.min_interval_minutes === 0
        && typeof interval === "number" && Number.isSafeInteger(interval) && interval > 0) {
      return ended + Math.max(minSeconds * 1000, waiting && proof.delivered_live_steer === true ? 0 : interval);
    }
  } catch (error) {
    if (!(error instanceof EffectRuntimeRequestError)) throw error;
  }
  return null;
}

function closedTaskWindow(run: JsonObject, proof: JsonObject): boolean {
  const receipt = object(run.receipt), selected = object(run.agent_selection);
  if ((run.result_kind !== "wait" && run.result_kind !== "user_action_required")
      || object(receipt.commit_eligibility).scheduler_ack !== false
      || !proof.source || proof.source !== proof.journal_host || proof.automatic !== true) return false;
  const binding = unspentBinding(run, proof);
  return binding?.binding_kind === "todo" && binding.todo_id === object(receipt.lineage).todo_id
    && (has(run, "agent_selection") ? selected.todo_id === binding.todo_id && selected.host_invoked === true
      : proof.bound_todo === binding.todo_id);
}

function unspentStop(result: JsonObject, evidence: unknown): boolean {
  const receipt = object(result.receipt), effects = object(result.effects);
  return result.status === "stopped" && result.quota_slot_spend_count === 0
    && effects.quota_spent === false && effects.scheduler_acknowledged === false
    && object(receipt.commit_eligibility).writeback === false && object(receipt.commit_eligibility).quota_spend === false
    && (effects.state_written === false
      || (effects.state_written === true
        && (stoppedBeforeWriteback(result, evidence) || hookStoppedBeforeWriteback(result, evidence))));
}

/** A resumed settlement has no second host call or selection. Keep the
 * original selection and the exact recovered receipt as separate facts.
 * This proof can only retain the exhausted choice, never grant it a step. */
function exhaustedRecovery(original: JsonObject, value: unknown, actor: JsonObject): JsonObject {
  const run = object(value), selection = object(original.agent_selection);
  const receipt = object(run.receipt), origin = object(receipt.lineage);
  const interrupted = original.status === "failed"
    ? repairedInvocation(run, original, actor)
    : original.schema_version === "loopx_turn_execution_v0" && original.ok === false
      && original.mode === "run_once" && original.effects_scope === "current_invocation"
      && !has(original, "receipt") && !has(original, "result_kind") && !has(original, "status")
      && !has(original, "settlement_result");
  if (!interrupted || object(original.effects).host_invoked !== true || selection.host_invoked !== true
      || !text(selection.todo_id) || selection.todo_id !== origin.todo_id
      || origin.agent_id !== actor.agent_id || origin.goal_id !== actor.goal_id
      || !text(original.resume_turn_key) || original.resume_turn_key !== receipt.turn_key
      || run.ok !== true || run.result_kind !== "validated_progress" || run.status !== "committed"
      || run.dry_run !== false || run.execution_mode !== "isolated-headless" || typeof run.replayed !== "boolean"
      || run.quota_slot_spend_count !== 1 || object(run.effects).host_invoked !== false) return {};
  return qualifyExecution(run).status === "committed" ? {exclude_todo_id: selection.todo_id} : {};
}

// A stale replan can be rejected between validation and writeback. Only a
// definitive rejection permits a fresh replan. Never replay the stale payload.
function rejectedReplanWriteback(result: JsonObject, observed: JsonObject, recovery: JsonObject): boolean {
  const settlement = object(result.settlement_result), failure = object(settlement.failure);
  const receipt = object(result.receipt), validation = object(result.validation);
  const steps = settlement.receipts;
  return result.error_code === "stride_review_basis_mismatch"
    && recovery.reinvoke_host === false && recovery.resume_from === "durable_writeback"
    && recovery.reason === "retry_failed_phase" && receipt.failed_phase === "durable_writeback"
    && isDeepStrictEqual(receipt.completed_phases, ["host_execute", "typed_result", "validation"])
    && validation.ok === true && validation.status === "passed" && validation.validator_kind === "callback"
    && observed.settlement_matches === true && settlement.ok === false
    && failure.kind === "writeback_rejected" && failure.step_kind === "durable_writeback"
    && Array.isArray(steps) && steps.length === 1 && object(steps[0]).step_kind === "validation"
    && object(steps[0]).status === "committed" && object(steps[0]).effect_id === receipt.settlement_effect_id;
}

// A rejected contract has no normalized answer to cite. Match both
// records at the exact failure boundary before considering a fresh wake.
function failedBeforeTaskValidation(result: JsonObject, observed: JsonObject): boolean {
  const receipt = object(result.receipt), hostFailure = result.result_kind === "host_failure";
  const phases = hostFailure ? [] : ["host_execute", "typed_result"];
  if (observed.has_result !== false || observed.has_attempted_effect !== false
      || !isDeepStrictEqual(observed.host, result.host)
      || !isDeepStrictEqual(observed.completed_phases, phases) || !isDeepStrictEqual(receipt.completed_phases, phases))
    return false;
  if (hostFailure) return receipt.failed_phase === "host_execute" && isDeepStrictEqual(observed.host_failure, result.host_failure);
  return result.result_kind === "validation_failed" && receipt.failed_phase === "validation"
    && result.validation_stage === "host_result_contract" && observed.validation_stage === result.validation_stage
    && !has(observed, "host_failure") && !has(result, "host_failure")
    && !has(observed, "task_validation") && result.validation == null;
}

// An interrupted launch and an interrupted write must identify the same
// outstanding review. Only the latter has a validated answer to preserve.
function automaticReview(actor: JsonObject, proof: JsonObject, obligation: unknown) {
  if (!has(proof, "identity")) return null;
  const binding = automaticBinding(actor, proof), route = object(proof.route);
  return binding?.binding_kind === "autonomous_replan" && binding.replan_obligation_id === obligation
    && proof.obligation === obligation && proof.delivered_obligation === obligation
    && !!text(proof.context) && proof.context === proof.delivered
    && route.kind === "replan_required" && route.selected_todo === null ? binding : null;
}

// A lost response gives no authority to run the original host again.
function interruptedManagedInvocation(result: JsonObject, proof: JsonObject, attempt: 0 | 1): boolean {
  const observed = object(result.journal_observation);
  return proof.attempt === attempt
    && object(proof.host).kind === proof.source && object(proof.host).executable === "built-in"
    && proof.has_attempted_effect === false && proof.settlement_matches === false
    && !has(proof, "host_failure") && !has(proof, "validation_stage")
    && !!text(proof.turn_key) && result.resume_turn_key === proof.turn_key
    && result.schema_version === "loopx_turn_execution_v0" && result.ok === false && interruptedInvocation(result)
    && !has(result, "agent_selection") && !has(result, "scheduler") && !has(result, "host_failure")
    && interruptedInvocationEffects(result)
    && observed.scope === "original_turn" && observed.status === "observed";
}

function interruptedLaunch(result: JsonObject, proof: JsonObject, attempts: 0 | 1): boolean {
  const inspection = object(proof.inspection);
  const corroborates = attempts === 0 ? unstartedHost : unresolvedHostStart;
  return interruptedManagedInvocation(result, proof, attempts)
    && proof.has_result === false && proof.receipt === null
    && !has(proof, "task_validation") && isDeepStrictEqual(proof.completed_phases, [])
    && inspection.replay_legal === false && corroborates(object(result.journal_observation)) && corroborates(inspection);
}

// The selector reserves the start. Its worker resumes the same reservation
// and sees a waiting clock. Only the original journal can explain this write.
// A new nomination still has to pass nextTaskWindow against current policy.
function failureStartMatches(result: JsonObject, proof: JsonObject): boolean {
  if (object(result.agent_selection).host_invoked !== true) return unspentStateWritten(result);
  const failedHost = result.result_kind === "host_failure";
  if (!has(result, "admission") && !has(proof, "admission")) {
    return repeatableTurnStart(result, failedHost) && unspentStateWritten(result);
  }
  const start = object(proof.admission);
  if (proof.automatic !== true || !isDeepStrictEqual(result.admission, proof.admission)
      || start.admitted !== true || start.reserved !== true || start.resumed !== true
      || start.pre_model_admission !== "managed_turn_only" || start.reason !== "resumed_unstarted_reservation"
      || object(result.effects).state_written !== true || !repeatableTurnStart(result, failedHost, true)) return false;
  try {
    const cadence = requireAgentCadenceReadback(proof.cadence, object(proof.identity));
    const clock = object(cadence.eligibility);
    return !!cadence.min_interval_minutes && cadence.min_interval_minutes === start.min_interval_minutes
      && clock.state === "waiting" && clock.next_eligible_at_ms === start.next_eligible_at_ms;
  } catch (error) {
    if (error instanceof EffectRuntimeRequestError) return false;
    throw error;
  }
}

function unspentFirstFailure(result: JsonObject, observed: JsonObject): boolean {
  const receipt = object(result.receipt), eligibility = object(receipt.commit_eligibility);
  const effects = object(result.effects);
  return result.mode === "run_once" && result.resume_turn_key === receipt.turn_key
    && result.quota_slot_spend_count === 0 && result.settlement_result == null
    && failureStartMatches(result, observed) && effects.quota_spent === false && effects.scheduler_acknowledged === false
    && eligibility.writeback === false && eligibility.quota_spend === false && eligibility.scheduler_ack === false
    && failedBeforeTaskValidation(result, observed) && observed.attempt === 1
    && object(result.scheduler).completed !== true;
}

function provenReplanHostFailure(result: JsonObject, observed: JsonObject, obligation: unknown): boolean {
  const recovery = object(observed.recovery), binding = unspentBinding(result, observed);
  const host = object(result.host).kind;
  return result.status === "failed" && unspentFirstFailure(result, observed) && result.agent_selection == null
    && observed.automatic === true && object(observed.route).kind === "replan_required"
    && object(observed.route).selected_todo == null
    && binding?.binding_kind === "autonomous_replan" && binding.replan_obligation_id === obligation
    && typeof host === "string" && !!host.trim()
    && isDeepStrictEqual(result.admission, observed.admission)
    && !has(observed, "cited") && !has(observed, "cited_obligation") && !has(observed, "host_kind")
    && !has(observed, "validation") && observed.settlement_matches === false
    && recovery.schema_version === "loopx_turn_recovery_decision_v0"
    && recovery.retry_failed === true && recovery.can_continue === true && recovery.action === "continue"
    && recovery.reinvoke_host === true && recovery.resume_from === "host_execute";
}

function provenReplanRejection(result: JsonObject, observed: JsonObject, obligation: unknown): boolean {
  const recovery = object(observed.recovery);
  const receipt = object(result.receipt), eligibility = object(receipt.commit_eligibility);
  const effects = object(result.effects), binding = unspentBinding(result, observed);
  if (result.status !== "failed" || result.mode !== "run_once"
      || result.resume_turn_key !== receipt.turn_key || result.agent_selection != null || result.quota_slot_spend_count !== 0
      || !unspentStateWritten(result) || effects.quota_spent !== false || effects.scheduler_acknowledged !== false
      || eligibility.writeback !== false || eligibility.quota_spend !== false || eligibility.scheduler_ack !== false
      || observed.automatic !== true
      || object(observed.route).kind !== "replan_required" || object(observed.route).selected_todo != null
      || binding?.binding_kind !== "autonomous_replan" || binding.replan_obligation_id !== obligation
      || recovery.schema_version !== "loopx_turn_recovery_decision_v0"
      || recovery.retry_failed !== true || recovery.can_continue !== true
      || recovery.action !== "continue" || observed.validation_stage !== result.validation_stage) return false;
  if (observed.validation_stage !== "task_postcondition" || observed.host_kind !== "replan_required"
      || observed.cited_obligation !== obligation || observed.cited !== observed.context
      || !isDeepStrictEqual(observed.validation, result.validation)) return false;
  if (result.result_kind === "writeback_failed") return rejectedReplanWriteback(result, observed, recovery);
  if (result.result_kind !== "validation_failed" || result.settlement_result != null || observed.settlement_matches === true
      || recovery.reinvoke_host !== true || recovery.resume_from !== "host_execute") return false;
  try {
    const failure = object(taskValidationFailure(result).failure);
    return failure.validator_kind === "callback" && failure.status === "failed" && failure.recovery_kind === "replan_required";
  } catch (error) {
    if (error instanceof EffectRuntimeRequestError) return false;
    throw error;
  }
}

// Both callers have already matched the receipt against the original journal.
// Qualification here does not grant another invocation.
function observedHostFailure(result: JsonObject, observed: JsonObject): JsonObject | null {
  try {
    const failure = normalizeHostFailure(result.host_failure);
    return failure.attempt === observed.attempt && (failure.retryable === true || failure.kind === "unknown")
      ? failure : null;
  } catch (error) {
    if (error instanceof EffectRuntimeRequestError) return null;
    throw error;
  }
}

/** The independent monitor remains due after a failed read. This can only
 * close the old window, never retry its host or certify a successful poll. */
function closedWatch(result: JsonObject, evidence: unknown, decision: JsonObject, actor: JsonObject): boolean {
  const facts = object(evidence), source = object(facts.source), selected = object(decision.selected_todo);
  const receipt = object(result.receipt), origin = object(receipt.lineage);
  const hostFailed = result.result_kind === "host_failure";
  const contractValidationFailed = result.result_kind === "validation_failed"
    && result.validation_stage === "host_result_contract";
  const failed = hostFailed || contractValidationFailed;
  const matches = (todo: JsonObject) => todo.task_class === "continuous_monitor" && todo.status === "open"
    && todo.claimed_by === actor.agent_id && todo.todo_id === source.todo_id && todo.next_due_at === source.next_due_at;
  const monitorAction = decision.effective_action === EffectiveAction.NORMAL_RUN
    || decision.effective_action === EffectiveAction.MONITOR_DUE;
  if (!monitorAction || !matches(selected)
      || !text(source.todo_id) || !text(source.target_key) || source.target_key !== selected.target_key
      || !text(source.next_due_at) || !text(source.cadence) || source.todo_id !== origin.todo_id
      || facts.host !== "codex-app-server"
      || object(result.host).kind !== facts.host
      || object(result.scheduler).completed === true
      || !originalScheduledExecution(result, actor, !failed) || result.mode !== "run_once"
      || result.agent_selection != null || result.settlement_result != null || result.quota_slot_spend_count !== 0
      || !unspentStateWritten(result) || object(result.effects).quota_spent !== false
      || object(result.effects).scheduler_acknowledged !== false
      || object(receipt.commit_eligibility).scheduler_ack !== false) return false;
  if (!failed) return result.result_kind === "wait" && unspentStop(result, facts.journal ?? null);
  const observed = object(facts.journal), binding = unspentBinding(result, observed);
  if (binding?.binding_kind !== "todo" || binding.todo_id !== source.todo_id
      || result.status !== "failed" || result.resume_turn_key !== receipt.turn_key
      || object(receipt.commit_eligibility).writeback !== false || object(receipt.commit_eligibility).quota_spend !== false
      || !matches(object(observed.selected)) || !failedBeforeTaskValidation(result, observed)) return false;
  try {
    const cadence = requireAgentCadenceReadback(observed.cadence, actor);
    const admission = object(observed.admission);
    // Quota persists a reservation only for a configured minimum. Its
    // absence needs positive evidence from this attempt's own contract.
    if (!isDeepStrictEqual(result.admission, observed.admission)) return false;
    if (object(cadence.eligibility).state === "unconfigured") {
      if (cadence.min_interval_minutes !== 0 || has(observed, "admission") || has(result, "admission")) return false;
    } else if (object(cadence.eligibility).state !== "eligible" || !cadence.min_interval_minutes
        || admission.admitted !== true || admission.reserved !== true
        || admission.min_interval_minutes !== cadence.min_interval_minutes) return false;
    if (contractValidationFailed) {
      return typeof observed.attempt === "number" && Number.isInteger(observed.attempt) && observed.attempt >= 1;
    }
    return observedHostFailure(result, observed) !== null;
  } catch (error) {
    if (error instanceof EffectRuntimeRequestError) return false;
    throw error;
  }
}

/** Never infer re-entry from the current executor alone. Handoffs are newest
 * first. A gap or an intervening executor breaks the link to the old attempt. */
function witnessedTransition(params: JsonObject, stop: string, start: string): boolean {
  if (!params.source || !params.target) return false;
  if (params.source === params.target) return true;
  if (!Array.isArray(params.transitions)) return false;
  let ceiling = "";
  for (const item of params.transitions) {
    const edge = object(item), at = edge.at;
    if (typeof at !== "string" || at <= stop || (ceiling && at >= ceiling)) return false;
    if (at <= start) return edge.source === params.source && edge.target === params.target;
    ceiling = at;
  }
  return false;
}

function changedExecutor(proof: JsonObject): boolean {
  return proof.source !== proof.target && typeof proof.stop === "string" && typeof proof.start === "string"
    && witnessedTransition(proof, proof.stop, proof.start);
}

/** A later receipt consumes its own slot. A recovered selection can return
 * to normal admission without changing the previous attempt or its debit. */
function directProgress(params: JsonObject): boolean {
  const {stop, start, end, upper} = params;
  if (typeof stop !== "string" || typeof start !== "string" || typeof end !== "string"
      || typeof upper !== "string" || !(stop < start && start <= end)) return false;
  if (params.following ? end >= upper : params.indexed ? end > upper : end !== upper) return false;
  if (!witnessedTransition(params, stop, start)) return false;
  const next = object(params.progress);
  if (next.ok !== true || next.status !== "committed" || next.result_kind !== "validated_progress"
      || next.replayed !== false || next.dry_run !== false) return false;
  if (!has(params, "execution")) return true; // Gap eligibility is checked by its original recovery owner.
  const previous = object(params.execution), effects = object(previous.effects);
  const observed = object(params.stop_observation);
  const worker = params.indexed === true && previous.status === "failed" && observed.journal_host === params.source
    && workerFailureDelay(previous, observed) !== null;
  if (params.indexed) {
    const actor = object(params.actor);
    if (!originalScheduledExecution(next, actor) || qualifyExecution(next).status !== "committed"
        || object(object(next.receipt).lineage).todo_id !== params.todo_id) return false;
    if (observed.automatic === true && !worker) {
      const todo = text(params.todo_id), selected = object(previous.agent_selection);
      const receipt = object(previous.receipt), later = object(next.receipt);
      return !!todo && selected.todo_id === todo && selected.host_invoked === true
        && (interruptedSelection(previous) || (isSelectedRepair(previous) && originalScheduledExecution(previous, actor)
          && object(receipt.lineage).todo_id === todo))
        && taskBinding(actor, observed, previous, todo) === true
        && observed.turn_key !== later.turn_key && object(observed.identity).effect_id !== later.settlement_effect_id;
    }
  }
  if (previous.replayed !== false || effects.quota_spent !== false || effects.scheduler_acknowledged !== false) return false;
  if (previous.status === "stopped" && previous.ok === true && previous.result_kind === "wait") {
    if (params.indexed && (!originalScheduledExecution(previous, object(params.actor))
        || object(object(previous.receipt).lineage).todo_id !== params.todo_id)) return false;
    return effects.state_written === false || (effects.state_written === true
      && stoppedBeforeWriteback(previous, params.stop_observation));
  }
  const receipt = object(previous.receipt), eligibility = object(receipt.commit_eligibility);
  const actor = object(params.actor), later = object(next.receipt);
  // The host may have acted even when its failure is unclassified. Only the
  // later commit counts. Never retry or settle the old selection here.
  const failure = object(previous.host_failure);
  const reconciled = worker || (observed.automatic !== true && previous.result_kind === "host_failure"
      && previous.error_code === "quota_exhausted" && failure.kind === "quota_exhausted");
  const unsettledHostFailure = (failure.kind === "executor_timeout" || failure.kind === "unknown")
    && previous.error_code == null
    && previous.mode === "run_once" && object(previous.host).kind === params.source
    && object(previous.host).executable === "built-in" && previous.resume_turn_key === receipt.turn_key
    && typeof observed.attempt === "number" && Number.isSafeInteger(observed.attempt) && observed.attempt > 0
    && isDeepStrictEqual(failure, hostFailureRecordRequest({kind: failure.kind, attempt_text: String(observed.attempt)}))
    && failedBeforeTaskValidation(previous, observed);
  return params.indexed === true && previous.status === "failed"
    && (reconciled || (previous.result_kind === "host_failure" && unsettledHostFailure))
    && previous.quota_slot_spend_count === 0 && previous.settlement_result == null
    && (effects.state_written === true || effects.state_written === false)
    && eligibility.writeback === false && eligibility.quota_spend === false && eligibility.scheduler_ack === false
    && originalScheduledExecution(previous, actor, false) && stoppedBeforeWriteback(previous, params.stop_observation)
    && receipt.turn_key !== later.turn_key && receipt.settlement_effect_id !== later.settlement_effect_id
    && object(receipt.lineage).todo_id === params.todo_id;
}

function automaticBinding(actor: JsonObject, proof: JsonObject) {
  const inspection = object(proof.inspection);
  const binding = settlementIdentityFromPlan({settlement_plan: {identity: proof.identity}}).value;
  if (proof.automatic !== true || !proof.source || proof.source !== proof.journal_host
      || inspection.schema_version !== "loopx_turn_journal_inspection_v1"
      || inspection.journal_consistent !== true || inspection.turn_key_matches !== true
      || inspection.goal_matches !== true || inspection.owner_matches !== true
      || !binding || binding.goal_id !== actor.goal_id || binding.agent_id !== actor.agent_id
      || binding.turn_instance_id !== proof.request_instance) return null;
  return binding;
}

// A fresh, separately admitted task can reconcile its predecessor. This
// neither retries the old invocation nor makes its receipt count as progress.
function taskBinding(actor: JsonObject, proof: JsonObject, result: JsonObject, todo: string): boolean | null {
  const inspection = object(proof.inspection), binding = automaticBinding(actor, proof);
  if (binding?.binding_kind !== "todo" || binding.todo_id !== todo
      || (proof.source !== proof.target && !changedExecutor(proof))) return null;
  if (has(result, "receipt")) {
    const receipt = object(result.receipt);
    if (inspection.journal_status !== "committed" || !isDeepStrictEqual(proof.receipt, receipt)
        || receipt.turn_key !== proof.turn_key || receipt.settlement_effect_id !== binding.effect_id) return false;
  } else if (proof.receipt !== null || !unresolvedHostStart(inspection)) return null;
  return turnStartHookMutation(result) !== null;
}

function interruptedBoundAttempt(run: JsonObject, actor: JsonObject, proof: JsonObject, todo: string): boolean {
  if (!todo || proof.bound_todo !== todo || proof.planned_todo !== todo || proof.has_usage !== false
      || (proof.source !== "codex-app-server" && proof.source !== "oar")) return false;
  if (proof.receipt === null) {
    // A lock can interrupt the second journal write, before the durable
    // host-attempt marker. Only a new nomination can open the next window.
    if (run.error_code === "lock_acquire_timeout") {
      const binding = automaticBinding(actor, proof);
      return binding?.binding_kind === "todo" && binding.todo_id === todo && proof.source === proof.target
        && turnStartHookMutation(run, true) === false && interruptedLaunch(run, proof, 0);
    }
    return run.error_code === "goal_authority_unavailable"
      && taskBinding(actor, proof, run, todo) === true && interruptedLaunch(run, proof, 1);
  }
  // Core can finish validation after Chat lost the reply. Only a terminal,
  // effect-free wait may reopen the task at the next normal admission.
  const receipt = object(proof.receipt), eligible = object(receipt.commit_eligibility);
  const validation = object(proof.task_validation), observed = object(run.journal_observation);
  const recovery = object(observed.recovery_decision);
  return interruptedManagedInvocation(run, proof, 1) && proof.source === proof.target && proof.has_result === true
    && observed.journal_consistent === true && observed.journal_status === "in_progress"
    && recovery.action === "continue" && recovery.resume_from === "validation" && recovery.reinvoke_host === false
    && automaticBinding(actor, proof)?.todo_id === todo
    && receipt.schema_version === "loopx_turn_receipt_validation_v0" && receipt.ok === true
    && receipt.status === "stopped" && receipt.result_kind === "wait" && object(receipt.lineage).todo_id === todo
    && eligible.writeback === false && eligible.quota_spend === false && eligible.scheduler_ack === false
    && validation.ok === true && validation.status === "not_required" && validation.validator_kind === "stop_result"
    && isDeepStrictEqual(proof.completed_phases, ["host_execute", "typed_result", "validation"])
    && isDeepStrictEqual(receipt.completed_phases, proof.completed_phases)
    && unspentReceiptBinding(receipt, proof, receipt.status, receipt.result_kind)?.binding_kind === "todo";
}

function reviewedWorkerFailure(run: JsonObject, proof: JsonObject, todo: string): boolean {
  return run.result_kind === "host_failure" && proof.automatic === true
    && proof.source === proof.target && proof.reviewed_todo === todo
    && ((object(run.host_failure).kind === "unknown" && run.error_code == null)
      || (proof.source === "codex-app-server" && run.error_code === "context_window_exceeded"
        && isDeepStrictEqual(run.host_failure, hostFailureRecordRequest({kind: run.error_code, attempt_text: "1"}))));
}

// Both a handoff and the subsequent admission need the original failed worker.
// Qualifying the receipt alone never retries the host or reopens a task.
function originalFailedWorker(run: JsonObject, actor: JsonObject, proof: JsonObject, todo: string): boolean {
  const binding = unspentBinding(run, proof);
  return !!todo && proof.bound_todo === todo && !has(run, "agent_selection")
    && binding?.binding_kind === "todo" && binding.todo_id === todo
    && proof.source === proof.journal_host && proof.source === proof.target
    && run.status === "failed" && originalScheduledExecution(run, actor, false)
    && proof.automatic === true && repeatableTurnStart(run, run.result_kind === "host_failure");
}

function overflowHandoff(params: JsonObject): boolean {
  const run = object(params.execution), proof = object(params.stop_observation);
  const host = object(run.host), todo = text(params.todo_id);
  const kind = params.legacy === true ? "unknown" : "context_window_exceeded";
  return host.kind === "codex-app-server" && host.executable === "built-in"
    && proof.source === host.kind && run.result_kind === "host_failure"
    && (params.legacy === true ? run.error_code == null : run.error_code === kind)
    && isDeepStrictEqual(run.host_failure, hostFailureRecordRequest({kind, attempt_text: "1"}))
    && (params.todo_id === null
      ? originalScheduledExecution(run, object(params.actor), false) && proof.source === proof.journal_host
        && !!text(proof.obligation) && proof.obligation === proof.delivered_obligation
        && !!text(proof.context) && proof.context === proof.delivered
        && provenReplanHostFailure(run, proof, proof.obligation)
      : object(run.effects).state_written === false && unspentFirstFailure(run, proof)
        && originalFailedWorker(run, object(params.actor), proof, todo));
}

// A repair or blocked no-spend writeback closes only its own slot, without progress credit.
// A recovered writeback must still explain the original interrupted invocation.
function closedBoundWindow(run: JsonObject, actor: JsonObject, proof: JsonObject): boolean {
  const receipt = object(run.receipt), origin = object(receipt.lineage), todo = text(origin.todo_id);
  const reviewed = reviewedWorkerFailure(run, proof, todo);
  // A provider cooldown closes a failed slot, never the task itself.
  // Unknown failures still need a settled review of this specific Todo.
  if (run.result_kind === "validation_failed" || reviewed || isQuotaExhaustedHostFailure(run)) {
    return originalFailedWorker(run, actor, proof, todo) && workerFailureDelay(run, proof, reviewed) !== null;
  }
  if (run.status !== "committed" || (run.result_kind !== "repair_required" && !blockedNoSpendWriteback(run))) return false;
  const eligibility = object(receipt.commit_eligibility), recorded = object(object(proof.inspection).recorded_effects);
  const original = run.replayed === true ? object(proof.interrupted) : run;
  return !!todo && proof.bound_todo === todo && !has(original, "agent_selection")
    && origin.goal_id === actor.goal_id && origin.agent_id === actor.agent_id
    && run.quota_slot_spend_count === (eligibility.quota_spend ? 1 : 0)
    && eligibility.writeback === true && typeof eligibility.quota_spend === "boolean"
    && recorded.host_invoked === true && recorded.state_written === true && recorded.quota_spent === eligibility.quota_spend
    && object(run.scheduler).completed === true && object(run.settlement_result).ok === true
    && turnStartHookMutation(original, true) !== null
    && (run.replayed === true ? repairedInvocation(run, original, actor)
      : originalScheduledExecution(run, actor) && object(run.effects).state_written === true
        && object(run.effects).quota_spent === eligibility.quota_spend)
    && taskBinding(actor, proof, run, todo) === true;
}

function retryDelaySeconds(failure: JsonObject): number | null {
  return hostFailureRetryCheck(failure, true)?.outcome === "passed" ? Number(object(failure.retry).backoff_seconds) : null;
}

function hostCodeMatches(code: unknown, kind: unknown): boolean {
  return code == null || code === kind
    || (kind === "transport_lost" && code === "transport_disconnected")
    || (kind === "executor_timeout" && (code === "idle_timeout" || code === "hard_timeout"));
}

// A closed worker attempt may open a fresh task window. Never replay the
// selector or settle its failed receipt. Unclassified failures need a review.
function workerFailureDelay(result: JsonObject, proof: JsonObject, reviewed = false): number | null {
  const host = object(result.host);
  if (proof.journal_host !== host.kind || !text(host.kind)
      || host.executable !== "built-in" || !unspentFirstFailure(result, proof)) return null;
  if (result.result_kind === "validation_failed") {
    return result.error_code == null && proof.automatic === true
      && isDeepStrictEqual(result.admission, proof.admission) ? 0 : null;
  }
  if (isQuotaExhaustedHostFailure(result)) {
    const kind = object(result.host_failure).kind;
    return (result.error_code == null || result.error_code === "quota_exhausted")
      && isDeepStrictEqual(result.host_failure, hostFailureRecordRequest({kind, attempt_text: "1"}))
      ? quotaCooldownSeconds(result) : null;
  }
  // A reviewed overflow opens a new window only for the explicitly retained task.
  if (reviewed && result.error_code === "context_window_exceeded") return 0;
  const failure = observedHostFailure(result, proof);
  if (!failure || !hostCodeMatches(result.error_code, failure.kind)) return null;
  if (failure.kind === "unknown") return reviewed ? 0 : null;
  return retryDelaySeconds(failure);
}

function retainedSelection(decision: JsonObject, actor: JsonObject, proof: JsonObject,
    result: JsonObject, todo: string): JsonObject {
  const held = {exclude_todo_id: todo};
  let cooldown = 0;
  if (result.status === "failed") {
    // A settled replan may reopen the selected task. Its original selection
    // stays terminal, and fresh admission still owns the next worker.
    const delay = workerFailureDelay(result, proof, reviewedWorkerFailure(result, proof, todo));
    const sameHost = proof.source === proof.target;
    if (delay === null || proof.automatic !== true || !stoppedBeforeWriteback(result, proof)
        || proof.source !== proof.journal_host
        || (!sameHost && (object(result.host_failure).retryable === true || !changedExecutor(proof)))) return held;
    cooldown = delay;
  } else {
    const bound = taskBinding(actor, proof, result, todo);
    if (bound === null) return {};
    if (!bound) return held;
  }
  const due = nextTaskWindow(decision, actor, proof, false, cooldown);
  const now = proof.observed_at_ms;
  return due !== null && typeof now === "number" && Number.isSafeInteger(now) && now >= due ? {resume_todo_id: todo} : held;
}

function interruptedSelection(result: JsonObject): boolean {
  const observation = object(result.journal_observation), effects = object(result.effects);
  return result.ok === false && !has(result, "receipt") && effects.host_invoked === true
    && effects.quota_spent === null && effects.scheduler_acknowledged === null
    && observation.scope === "original_turn" && observation.status === "observed" && unresolvedHostStart(observation);
}

function isSelectedRepair(result: JsonObject): boolean {
  return result.status === "committed" && result.result_kind === "repair_required"
    && object(result.agent_selection).host_invoked === true && object(object(result.receipt).commit_eligibility).writeback === true;
}

function scheduledReceipt(params: JsonObject, decision: JsonObject, fresh: JsonObject, actor: JsonObject,
  requestedObligation: unknown, pendingDelegation: unknown, waitCount: number | null,
  history: {host_failure_count: number}): JsonObject {
  const result = object(params.execution), receipt = object(result.receipt), origin = object(receipt.lineage);
  if (has(params, "watch_observation")) {
    return requestedObligation == null && fresh.route !== "replan_required"
      && closedWatch(result, params.watch_observation, decision, actor) ? {next_window: true} : {};
  }
  if (has(params, "recovered_progress")) {
    if (params.exhausted !== true || requestedObligation != null || fresh.route === "replan_required"
        || decision.effective_action !== EffectiveAction.NORMAL_RUN) return {};
    return exhaustedRecovery(result, params.recovered_progress, actor);
  }
  // Selection alone cannot establish whether dispatch happened. Only a
  // matching live journal may reopen the task in a separate admission.
  const observation = object(result.journal_observation), selected = object(result.agent_selection);
  const proof = object(params.stop_observation);
  if (fresh.route !== "replan_required" && decision.effective_action === EffectiveAction.NORMAL_RUN
      && requestedObligation == null && result.ok === false && !has(result, "receipt")
      && selected.host_invoked === true && typeof selected.todo_id === "string" && selected.todo_id
      && object(result.effects).quota_spent === null && object(result.effects).scheduler_acknowledged === null
      && observation.scope === "original_turn") {
    if (observation.status === "unavailable" && proof.selection_only === true
        && proof.journal === "absent" && changedExecutor(proof)) return {exclude_todo_id: selected.todo_id};
    if (interruptedSelection(result)) return retainedSelection(decision, actor, proof, result, selected.todo_id);
  }
  if (fresh.route === "replan_required" && interruptedInvocation(result)) {
    const obligation = object(decision.replan_action_packet).obligation_id;
    const review = object(params.review_observation);
    if (!obligation || requestedObligation !== obligation) return {};
    const binding = automaticReview(actor, review, obligation);
    if (!binding) return {};
    if (result.error_code === "goal_authority_unavailable"
        && (review.source === "codex-app-server" || (review.source === "oar"
          && (review.admitted_scope === "read_only_advisory" || review.admitted_scope === "workspace_write")))
        && interruptedLaunch(result, review, 1)) return replanFollowup(decision, waitCount, null);
    // A fresh decision on changed evidence never replays the old invocation.
    // Require the original validated Codex result and uncommitted writeback.
    const validation = object(review.validation);
    if (result.ok !== false || result.schema_version !== "loopx_turn_execution_v0"
        || !text(review.turn_key) || result.resume_turn_key !== review.turn_key || review.receipt !== null
        || review.attempt !== 1 || review.source !== "codex-app-server" || object(review.host).kind !== review.source
        || object(review.host).executable !== "built-in" || has(review, "host_failure")
        || review.has_result !== true || review.validation_stage !== "task_postcondition"
        || review.settlement_matches !== false || review.host_kind !== "replan_required"
        || review.journal_result_kind !== review.host_kind || !isDeepStrictEqual(validation, review.task_validation)
        || validation.ok !== true || validation.status !== "passed" || validation.validator_kind !== "callback"
        || review.cited !== review.context || review.cited_obligation !== obligation
        || !pendingReviewWrite(result, object(review.inspection), review, binding.effect_id)) return {};
    return replanFollowup(decision, waitCount, {
      obligation: review.obligation, deliveredObligation: review.delivered_obligation,
      context: review.context, deliveredContext: review.delivered,
    });
  }
  const rejected = fresh.route === "replan_required"
    && (result.result_kind === "validation_failed" || result.result_kind === "writeback_failed"
      || result.result_kind === "host_failure");
  const failure = object(result.host_failure);
  const failedChoice = fresh.route !== "replan_required"
    && result.status === "failed"
    && result.ok === false
    && (result.result_kind === "host_failure" || result.result_kind === "validation_failed")
    && (result.result_kind !== "host_failure"
      || (failure.kind !== "contract_rejected" && (!text(result.error_code) || result.error_code === "quota_exhausted"
        || (failure.retryable === true && hostCodeMatches(result.error_code, failure.kind)))))
    && object(result.agent_selection).host_invoked === true
    && object(result.effects).host_invoked === true
    && object(result.effects).quota_spent === false
    && object(receipt.commit_eligibility).writeback === false
    && object(receipt.commit_eligibility).quota_spend === false
    && object(receipt.commit_eligibility).scheduler_ack === false
    && result.quota_slot_spend_count === 0;
  const nominated = object(decision.selected_todo);
  const interrupted = fresh.route !== "replan_required" && !has(result, "receipt")
    && interruptedBoundAttempt(result, actor, proof, text(nominated.todo_id));
  const closed = fresh.route !== "replan_required" && closedBoundWindow(result, actor, proof);
  if (!interrupted && !closed && !originalScheduledExecution(result, actor, !rejected && !failedChoice)) return {};
  const stopped = unspentStop(result, params.stop_observation);
  if (fresh.route === "replan_required") {
    const obligation = object(decision.replan_action_packet).obligation_id;
    if (!obligation || origin.todo_id !== "" || origin.replan_obligation_id !== obligation
        || requestedObligation !== obligation) return {};
    if (stopped && result.result_kind === "wait") return replanFollowup(decision, waitCount, null);
    const observed = object(params.review_observation);
    let retryAfterSeconds: number | undefined;
    const malformed = result.result_kind === "validation_failed" && result.validation_stage === "host_result_contract";
    if ((malformed || result.result_kind === "host_failure") && !provenReplanHostFailure(result, observed, obligation)) return {};
    if (malformed) {
      if (object(observed.recovery).reason !== "retry_failed_phase") return {};
      // Share the worker's no-effect proof and this obligation's host retry
      // budget. Quota still decides whether to wait or act on new evidence.
      if (observed.source === observed.journal_host && object(result.effects).state_written === false
          && workerFailureDelay(result, observed) === 0 && ++history.host_failure_count === 1) retryAfterSeconds = 0;
    } else if (result.result_kind === "host_failure") {
      if (isQuotaExhaustedHostFailure(result)) {
        const attempt = typeof waitCount === "number" && Number.isSafeInteger(waitCount) && waitCount >= 1 ? waitCount : 1;
        return replanFollowup(decision, waitCount, null, quotaCooldownSeconds(result, attempt));
      }
      // The original request remains terminal. Unknown outcomes still
      // require a changed basis. Only explicit policy can retry unchanged work.
      const host = object(result.host), failure = observedHostFailure(result, observed);
      if (!failure || host.kind !== observed.source || host.executable !== "built-in") return {};
      const code = result.error_code;
      if (failure.kind === "unknown") {
        if (code != null || host.kind !== "codex-app-server") return {};
      } else {
        if (observed.journal_host !== host.kind || object(result.effects).state_written !== false) return {};
        if (!hostCodeMatches(code, failure.kind)) return {};
        const delay = retryDelaySeconds({...failure, attempt: ++history.host_failure_count});
        if (delay === null) return {};
        retryAfterSeconds = delay;
      }
    } else if (!provenReplanRejection(result, observed, obligation)) return {};
    return replanFollowup(decision, waitCount, {
      obligation: observed.obligation, deliveredObligation: observed.delivered_obligation,
      context: observed.context, deliveredContext: observed.delivered,
      priorDelegation: observed.pending_delegation, pendingDelegation, retryAfterSeconds,
    });
  }
  if (decision.effective_action !== EffectiveAction.NORMAL_RUN || requestedObligation != null) return {};
  const todo = interrupted ? proof.bound_todo : origin.todo_id;
  if (!todo) return {};
  const chosen = selected.todo_id === todo;
  const waiting = stopped && result.result_kind === "wait" && object(receipt.commit_eligibility).scheduler_ack === false;
  if ((interrupted || closed || waiting) && nominated.todo_id === todo && nominated.claimed_by === actor.agent_id
      && nominated.status === "open" && nominated.task_class === "advancement_task") {
    if (chosen && changedExecutor(proof) && proof.journal_host === proof.source
        && stoppedBeforeWriteback(result, proof)) return {};
    // Reconcile the original journal and require a fresh nomination. An
    // unresolved launch never grants permission to replay the original.
    const cooldown = closed && isQuotaExhaustedHostFailure(result) ? quotaCooldownSeconds(result) : 0;
    const due = nextTaskWindow(decision, actor, proof, waiting, cooldown), now = proof.observed_at_ms;
    if (due !== null && typeof now === "number" && Number.isSafeInteger(now)
        && (proof.source === proof.target || changedExecutor(proof)) && (interrupted || closed || closedTaskWindow(result, proof))) {
      return now >= due ? {resume_todo_id: todo} : {exclude_todo_id: todo, next_eligible_at_ms: due};
    }
  }
  if (!chosen) return {};
  // A request for input on one selected task stays visible and cannot be
  // retried here. Only fresh, independently eligible siblings may proceed.
  const heldChoice = result.status === "stopped" && (result.result_kind === "wait"
    || result.result_kind === "user_action_required");
  // A committed repair retains its own obligation, never continuation credit.
  if (isSelectedRepair(result) || failedChoice)
    return retainedSelection(decision, actor, proof, result, text(origin.todo_id));
  if (heldChoice || (params.exhausted === true && result.result_kind === "validated_progress"
      && qualifyExecution(result).status === "committed")) return {exclude_todo_id: origin.todo_id};
  return {};
}

/** Project a failed invocation onto the caller's existing pending record.
 * This never authorizes a new host invocation or settles the original Turn. */
function pendingAfterFailure(params: JsonObject): JsonObject {
  const result = object(params.execution), effects = object(result.effects);
  const observed = object(result.journal_observation), recorded = object(observed.recorded_effects);
  const failure = object(result.host_failure), code = result.error_code;
  const resuming = params.resuming === true;
  const preserve = {resume_turn_key: result.resume_turn_key};
  const hold = resuming ? {pause_before_dispatch: true} : preserve;
  if (unresolvedHostStart(observed) || preparedSpend(observed)) return hold;
  // A confirmed lease rejection on the original writeback retry is terminal
  // for the stale attempt, even when the journal still records preparation.
  const recovery = jsonObject(observed.recovery_decision) ?? jsonObject(result.recovery_decision)
    ?? object(object(result.recovery).planned);
  if (resuming && (effects.host_invoked == null || effects.host_invoked === false)
      && code === "refresh_task_lease_unavailable" && recovery.resume_from === "durable_writeback"
      && recovery.reinvoke_host === false && (!preparedWriteback(observed) || recovery.retry_failed === true))
    return {retire_reason: "frozen_writeback_failed"};
  if (preparedWriteback(observed)) return hold;
  if ((code === "current_turn_work_changed" || code === "current_turn_selection_changed"
      || code === "goal_launch_not_allowed")
      && has(effects, "host_invoked") && (effects.host_invoked === false || effects.host_invoked === null)
      && !effects.durable_writeback && !effects.quota_spent && !effects.scheduler_acknowledged
      && observed.available !== false && observed.status === "observed" && observed.scope === "original_turn"
      && observed.error == null && observed.readback_error == null && observed.journal_consistent === true
      && recorded.quota_spent === false && recorded.scheduler_acknowledged === false
      && (has(recorded, "state_written") ? recorded.state_written : recorded.durable_writeback) === false
      && (!has(recorded, "durable_writeback") || recorded.durable_writeback === false)) {
    // A pre-dispatch guard can increment the first attempt before rejecting it.
    const rejected = recorded.host_invoked === null && effects.host_invoked === false
      && isDeepStrictEqual(observed.completed_phases, []) && failure.kind === "contract_rejected"
      && object(params.integer_facts).failure_attempt === "1";
    return recorded.host_invoked === false || rejected ? {retire_reason: code} : hold;
  }
  if (!resuming) return preserve;
  if (effects.host_invoked === false && result.result_kind === "validation_failed"
      && result.validation_stage === "task_postcondition" && object(result.validation).status === "failed")
    return recovery.can_continue === false ? {retire_reason: "frozen_task_postcondition_failed"}
      : {...preserve, pause_postcondition: true};
  if (effects.host_invoked === false && result.result_kind === "writeback_failed")
    return {retire_reason: "frozen_writeback_failed"};
  return preserve;
}

/** One request carries all facts for the chosen public boundary. Preserve Python
 * input-error classes/messages; transport/internal failures remain runtime errors. */
export function controllerRequest(params: JsonObject): JsonObject {
  try {
    switch (params.operation) {
      case "pending_after_failure": return {ok: true, value: pendingAfterFailure(params)};
      case "overflow_handoff": return {ok: true, value: {eligible: overflowHandoff(params)}};
      case "direct_progress": return {ok: true, value: {eligible: directProgress(params)}};
      case "receipt": {
        const value = qualifyExecution(params.execution, object(params.integer_facts), params.request_identity);
        if (has(params, "original_task")) {
          const task = object(params.original_task);
          const replay = value.status === "committed" && value.result_kind === "validated_progress"
            && object(params.execution).replayed === true && !has(params, "interrupted");
          requireThat(matchesOriginalTask(object(value.lineage).todo_id, object(task.request), task, task.automatic,
            replay ? task.journal_selection : undefined),
            "Turn settlement does not match the original task selection");
        }
        if (has(params, "retirement")) {
          const {preparation, lease, turn_instance_id} = object(params.retirement);
          const {agent_id, todo_id} = object(value.lineage), proof = object(object(preparation).lease_proof);
          const held = object(lease);
          requireThat(value.status === "committed" && value.result_kind === "validated_progress"
            && typeof todo_id === "string" && isKnownReadyLeasePreparation(preparation, agent_id, todo_id)
            && held.todo_id === todo_id && held.owner === agent_id && held.goal_id === object(value.lineage).goal_id
            && held.status === "active" && held.idempotency_key === turn_instance_id
            && proof.idempotency_key === turn_instance_id && proof.expected_version === held.version
            && object(preparation).lease_epoch === held.lease_epoch,
          "committed progress does not own the held task generation");
        }
        if (has(params, "interrupted")) requireThat(
          repairedInvocation(object(params.execution), object(params.interrupted), object(value.lineage),
            jsonObject(params.original_task) ?? undefined),
          "interrupted Turn does not match this settlement",
        );
        return {ok: true, value};
      }
      case "route": return {ok: true, value: {route: typedTurnRoute(object(params.decision),
        jsonObject(params.historical_route_text) ?? undefined)}};
      case "progress_continuation":
      case "disposition": return {ok: true, value: decideLoopDisposition(params)};
      case "progress_history": return {ok: true, value: progressHistory(params)};
      case "reviewed_work": return {ok: true, value: reviewedWork(params)};
      case "scheduled_followup": return {ok: true, value: scheduledFollowup(params)};
      case "managed": return {ok: true, value: decideManagedStep(params)};
      default: throw new EffectRuntimeRequestError("unsupported Turn controller operation");
    }
  } catch (error) {
    if (!(error instanceof EffectRuntimeRequestError)) throw error;
    return {ok: false, error_type: error instanceof ControllerTypeError ? "TypeError" : "ValueError", message: error.message};
  }
}
