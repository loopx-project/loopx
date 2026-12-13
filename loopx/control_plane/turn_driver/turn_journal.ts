import { blockedCloseout, hasBlockedCloseout } from "./blocked_closeout.ts";
import { normalizeHostFailure, hostFailureRetryCheck } from "./host_failure.ts";
import transactionContract from "../turn_transaction_contract.json" with {
  type: "json",
};

import {
  SCOPED_SETTLEMENT_IDENTITY_SCHEMA_VERSION,
  SETTLEMENT_IDENTITY_SCHEMA_VERSION,
  SETTLEMENT_PLAN_SCHEMA_VERSION,
  settlementIdentityFromPlan,
  type EffectObservation,
  type EffectTurn,
} from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { BARE_SHA256_PATTERN, ENVELOPED_SHA256_PATTERN } from "../content_digest.ts";
import { parseExactGoalRef } from "../goals/goal_instance_identity.ts";
import { preparedAttemptViolation } from "./turn_journal_attempt_contract.ts";
import { recordedTurnEffects, type RecordedTurnEffects } from "./turn_journal_effect_readback.ts";
import { selectedWorkTodoId } from "../work_items/interaction_contract.ts";
import { turnPlanWorkSource, turnEnvelopeScopedSettlementIdentity } from "../quota/turn_envelope.ts";
import { sourceNumberTokens } from "../runtime_decode.ts";

export const TURN_JOURNAL_INSPECTION_SCHEMA_VERSION =
  "loopx_turn_journal_inspection_v1";

type JsonObject = Record<string, unknown>;

type WireGoalRef = Readonly<{
  goal_id: string;
  goal_instance_id: string;
}>;

export type TurnJournalGoalBinding =
  | Readonly<{ kind: "legacy" }>
  | Readonly<{ kind: "exact"; goal_ref: WireGoalRef }>
  | Readonly<{
    kind: "invalid";
    violation:
      | "goal_ref_binding_incomplete"
      | "goal_ref_binding_invalid"
      | "goal_ref_binding_mismatch";
  }>;

export interface TurnJournalInspectionRequest {
  schema_version: "loopx_turn_journal_interpretation_request_v0";
  journal: JsonObject;
  goal_id: string;
  agent_id: string;
  turn_key: string;
  retry_failed?: boolean;
  session_recovery_check?: TurnRecoveryCheck | null;
  source_number_tokens?: unknown;
}

export interface TurnRecoveryCheck {
  kind:
    | "journal_consistency"
    | "host_retry_policy"
    | "host_session_binding"
    | "prepared_effect_readback";
  outcome: "passed" | "failed" | "required";
  reason?: string;
  step_kind?: string;
}

export interface TurnRecoveryDecision {
  schema_version: "loopx_turn_recovery_decision_v0";
  action: "continue" | "return_existing" | "blocked";
  can_continue: boolean;
  resume_from: string | null;
  reinvoke_host: boolean;
  reason: string;
  retry_failed: boolean;
  checks: TurnRecoveryCheck[];
}

export interface TurnRecoveryAudit {
  schema_version: "loopx_turn_recovery_audit_v0";
  planned: TurnRecoveryDecision;
  actual: {
    status: "started" | "finished";
    journal_status: string;
    completed_phases: string[];
    host_invoked: boolean | null;
  };
}

interface CodexRoleConfiguration {
  host: "codex-cli";
  execution_mode: "isolated-headless";
  iteration_context: "fresh" | "resume";
  operator_input: boolean;
}

export function resolveCodexRoleConfiguration(
  predecessor: unknown, requested: unknown, operatorInput: unknown,
): CodexRoleConfiguration {
  const iteration_context = predecessor == null ? "fresh" : "resume";
  if (requested != null && requested !== iteration_context) {
    throw new EffectRuntimeRequestError(`Codex role preview requires ${iteration_context} context`);
  }
  return {
    host: "codex-cli", execution_mode: "isolated-headless", iteration_context,
    operator_input: operatorInput === true,
  };
}

export interface TurnJournalInspection {
  ok: true;
  schema_version: typeof TURN_JOURNAL_INSPECTION_SCHEMA_VERSION;
  decision: "replay_legal" | "replay_blocked";
  journal_status: string;
  replay_legal: boolean;
  goal_matches: boolean;
  owner_matches: boolean;
  turn_key_matches: boolean;
  phases_form_ordered_prefix: boolean;
  completed_phases: string[];
  tombstone_retained: boolean;
  violations: string[];
  journal_consistent: boolean;
  recovery_decision: TurnRecoveryDecision;
  last_recovery: TurnRecoveryAudit | null;
  recorded_effects: RecordedTurnEffects;
  codex_role_configuration?: CodexRoleConfiguration;
  effects: [];
}

export interface TurnJournalEffectContext {
  replay_legal: boolean;
  goal_matches: boolean;
  owner_matches: boolean;
  turn_key_matches: boolean;
  phases_form_ordered_prefix: boolean;
  journal_status: string;
  tombstone_retained: boolean;
  completed_phases: string[];
  violations: string[];
  journal_consistent: boolean;
  recovery_decision: TurnRecoveryDecision;
  last_recovery: TurnRecoveryAudit | null;
  recorded_effects: RecordedTurnEffects;
}

// Replay has its own verdict. It is not a quota decision and must not manufacture
// a second action vocabulary in the should-run effective_action slot.
export type TurnJournalEffect = Omit<EffectTurn<
  TurnJournalEffectContext,
  "replay_legal" | "replay_blocked"
>, "observation"> & {
  observation: Omit<EffectObservation<"replay_legal" | "replay_blocked">, "effective_action">;
};

export const transactionPhases = Object.freeze([...transactionContract.phases]);
export const supportedJournalStatuses: ReadonlySet<string> = new Set([
  "in_progress",
  "scheduler_action_required",
  "committed",
  "stopped",
  "failed",
]);
/** Snapshot constraints shared by write admission and historical readback. */
export function journalPhaseViolation(
  status: string, completedPhases: readonly string[], failedPhase: string | null,
): string | null {
  if (status === "committed" && completedPhases.length !== transactionPhases.length) {
    return "Committed Turn journal must contain the complete transaction prefix";
  }
  if (status === "stopped" && completedPhases.length !== 3) {
    return "Stopped Turn journal must end after validation";
  }
  if (status === "scheduler_action_required" && completedPhases.length !== 5) {
    return "Scheduler-pending Turn journal must end after settlement";
  }
  if (status === "in_progress" && completedPhases.length > 5) {
    return "In-progress Turn journal cannot claim scheduler completion";
  }
  if (status === "failed") {
    const nextPhase = transactionPhases[completedPhases.length] ?? null;
    const terminalCloseoutFailure = failedPhase === "terminal_closeout" && completedPhases.length === 5;
    if (!failedPhase || (failedPhase !== nextPhase && !terminalCloseoutFailure)) {
      return "Failed Turn journal must name the next uncompleted phase";
    }
  }
  return null;
}


function asObject(value: unknown): JsonObject {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as JsonObject)
    : {};
}

export function parseTurnJournalGoalBinding(
  journal: JsonObject,
): TurnJournalGoalBinding {
  const plan = asObject(journal.plan);
  const transaction = asObject(plan.transaction);
  const hasPlanRef = Object.hasOwn(plan, "goal_ref");
  const hasTransactionRef = Object.hasOwn(transaction, "goal_ref");
  if (!hasPlanRef && !hasTransactionRef) return { kind: "legacy" };
  if (!hasPlanRef || !hasTransactionRef) {
    return { kind: "invalid", violation: "goal_ref_binding_incomplete" };
  }
  const planned = parseExactGoalRef(plan.goal_ref);
  const transactionPlanned = parseExactGoalRef(transaction.goal_ref);
  if (planned.kind === "invalid" || transactionPlanned.kind === "invalid") {
    return { kind: "invalid", violation: "goal_ref_binding_invalid" };
  }
  const goalRef = {
    goal_id: planned.value.goalId.value,
    goal_instance_id: planned.value.goalInstanceId.value,
  };
  if (
    goalRef.goal_id !== transactionPlanned.value.goalId.value
    || goalRef.goal_instance_id !==
      transactionPlanned.value.goalInstanceId.value
  ) {
    return { kind: "invalid", violation: "goal_ref_binding_mismatch" };
  }
  return { kind: "exact", goal_ref: goalRef };
}

function isValidIdentity(value: unknown): value is string {
  return typeof value === "string" && value.trim().length > 0;
}

function identityState(
  requiredValues: unknown[],
  optionalValues: Array<[boolean, unknown]>,
  expected: unknown,
): [complete: boolean, matches: boolean] {
  const complete =
    requiredValues.every(isValidIdentity) &&
    optionalValues.every(([present, value]) => !present || isValidIdentity(value)) &&
    isValidIdentity(expected);
  const observed = requiredValues.filter(isValidIdentity);
  for (const [present, value] of optionalValues) {
    if (present && isValidIdentity(value)) observed.push(value);
  }
  if (isValidIdentity(expected)) observed.push(expected);
  return [complete, complete && new Set(observed).size === 1];
}

function typedSettlementIdentityState(
  envelope: JsonObject,
  transaction: JsonObject,
  settlement: JsonObject,
  identity: JsonObject,
  scopedIdentity?: JsonObject | null,
): [valid: boolean, turnInstanceMatches: boolean, bindingMatches: boolean] {
  if (
    settlement.schema_version !== SETTLEMENT_PLAN_SCHEMA_VERSION ||
    ![
      SETTLEMENT_IDENTITY_SCHEMA_VERSION,
      SCOPED_SETTLEMENT_IDENTITY_SCHEMA_VERSION,
    ].includes(String(identity.schema_version))
  ) {
    return [false, false, false];
  }
  const parsed = settlementIdentityFromPlan(transaction);
  if (parsed.failure !== null || parsed.value === null) {
    return [false, false, false];
  }
  const expectedTurnInstance = isValidIdentity(transaction.turn_instance_id)
    ? transaction.turn_instance_id
    : transaction.turn_key;
  const selectedTodoId = selectedWorkTodoId({
    selected_todo: asObject(envelope.action).selected_todo,
    task_orchestration_contract: envelope.task_orchestration_contract,
  });
  let bindingMatches = selectedTodoId !== null && parsed.value.binding_kind === "todo"
    && parsed.value.todo_id === selectedTodoId && parsed.value.binding_id === selectedTodoId;
  if (selectedTodoId === null && ["autonomous_replan", "request", "work_lane"].includes(parsed.value.binding_kind)) {
    try {
      bindingMatches = (scopedIdentity === undefined
        ? turnEnvelopeScopedSettlementIdentity(envelope, expectedTurnInstance) : scopedIdentity)?.effect_id
        === parsed.value.effect_id;
    } catch {
      bindingMatches = false; // Corrupt evidence remains a refusal, never a surrogate task.
    }
  }
  return [
    true,
    isValidIdentity(expectedTurnInstance) &&
      parsed.value.turn_instance_id === expectedTurnInstance,
    bindingMatches,
  ];
}

function stringifyPhase(value: unknown): string {
  if (value === null) return "None";
  if (value === true) return "True";
  if (value === false) return "False";
  return String(value);
}

function nonEmptyString(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

function isTodolessAutonomousReplanJournal(journal: JsonObject): boolean {
  const receipt = asObject(journal.receipt);
  const lineage = asObject(receipt.lineage);
  const plan = asObject(journal.plan);
  const identity = asObject(asObject(asObject(plan.transaction).settlement_plan).identity);
  const workContract = asObject(plan.work_contract);
  const route = asObject(plan.route);
  const envelopeAction = asObject(asObject(plan.turn_envelope).action);
  if (
    nonEmptyString(lineage.todo_id) ||
    nonEmptyString(identity.todo_id) ||
    Boolean(workContract.selected_todo) ||
    Boolean(route.selected_todo) ||
    Boolean(envelopeAction.selected_todo)
  ) {
    return false;
  }
  const obligation = asObject(workContract.autonomous_replan_obligation);
  return Boolean(
    nonEmptyString(lineage.replan_obligation_id) ||
      (identity.binding_kind === "autonomous_replan" && nonEmptyString(identity.replan_obligation_id)) ||
      nonEmptyString(obligation.obligation_id),
  );
}

function recoveryResumePhase(
  journal: JsonObject,
  completedPhases: string[],
  journalStatus: string,
): string | null {
  const receipt = asObject(journal.receipt);
  const failedPhase = typeof receipt.failed_phase === "string" ? receipt.failed_phase : "";
  const validationStage = typeof journal.validation_stage === "string"
    ? journal.validation_stage
    : "";
  const taskValidation = asObject(journal.task_validation);
  if (
    journalStatus === "failed" &&
    failedPhase === "validation" &&
    (validationStage !== "task_postcondition" ||
      (isTodolessAutonomousReplanJournal(journal) &&
        taskValidation.status === "failed"))
  ) {
    return "host_execute";
  }
  if (journalStatus === "failed" && failedPhase === "terminal_closeout") {
    return "terminal_closeout";
  }
  if (journalStatus === "failed" && transactionPhases.includes(failedPhase)) {
    return failedPhase;
  }
  if (journalStatus === "scheduler_action_required"
      || (completedPhases.length === 4 && asObject(journal.writeback).quota_closeout != null)) return "scheduler_apply";
  return transactionPhases[completedPhases.length] ?? null;
}

function preparedEffectCheck(
  journal: JsonObject,
  resumeFrom: string | null,
): TurnRecoveryCheck | null {
  if (!resumeFrom) return null;
  const attempts = asObject(journal.effect_attempts);
  const attempt = asObject(attempts[resumeFrom]);
  if (
    attempt.status !== "prepared" ||
    typeof attempt.effect_ref !== "string" ||
    attempt.effect_ref.length === 0
  ) {
    return null;
  }
  return {
    kind: "prepared_effect_readback",
    outcome: "required",
    step_kind: resumeFrom,
  };
}

function hostRetryPolicyCheck(journal: JsonObject): TurnRecoveryCheck | null {
  if (!Object.hasOwn(journal, "host_failure")) return null;
  let failure: JsonObject;
  try { failure = normalizeHostFailure(journal.host_failure); }
  catch (error) {
    if (!(error instanceof EffectRuntimeRequestError)) throw error;
    return {kind: "host_retry_policy", outcome: "failed", reason: "host_retry_contract_invalid"};
  }
  const attempt = failure.attempt;
  if (journal.host_attempt_count !== attempt)
    return {kind: "host_retry_policy", outcome: "failed", reason: "host_retry_contract_invalid"};
  return hostFailureRetryCheck(failure, true) as TurnRecoveryCheck | null;
}

function recoveryDecision(
  request: TurnJournalInspectionRequest,
  journal: JsonObject,
  completedPhases: string[],
  journalStatus: string,
  journalConsistent: boolean,
): TurnRecoveryDecision {
  const retryFailed = request.retry_failed === true;
  const checks: TurnRecoveryCheck[] = [{
    kind: "journal_consistency",
    outcome: journalConsistent ? "passed" : "failed",
  }];
  const base = {
    schema_version: "loopx_turn_recovery_decision_v0" as const,
    retry_failed: retryFailed,
    checks,
  };
  if (!journalConsistent) {
    return {
      ...base,
      action: "blocked",
      can_continue: false,
      resume_from: null,
      reinvoke_host: false,
      reason: "journal_inconsistent",
    };
  }
  if (["committed", "stopped"].includes(journalStatus)) {
    return {
      ...base,
      action: "return_existing",
      can_continue: false,
      resume_from: null,
      reinvoke_host: false,
      reason: "terminal_result_retained",
    };
  }

  const resumeFrom = recoveryResumePhase(journal, completedPhases, journalStatus);
  // A durable dispatch intent without its result cannot prove non-execution.
  if (journalStatus === "in_progress" && completedPhases.length < 2
    && journal.host_attempt_count !== 0) {
    return {
      ...base,
      action: "blocked",
      can_continue: false,
      resume_from: resumeFrom,
      reinvoke_host: false,
      reason: "host_outcome_unknown",
    };
  }
  if (journalStatus === "failed" && !retryFailed) {
    return {
      ...base,
      action: "return_existing",
      can_continue: false,
      resume_from: resumeFrom,
      reinvoke_host: false,
      reason: "failed_retry_not_requested",
    };
  }

  if (journalStatus === "failed" && resumeFrom === "host_execute" && journal.host_attempt_count !== 0
      && Object.hasOwn(asObject(asObject(journal.plan).host), "codex_role_preview")) {
    return {
      ...base,
      action: "blocked",
      can_continue: false,
      resume_from: resumeFrom,
      reinvoke_host: false,
      reason: "native_role_attempt_reconciliation_required",
    };
  }

  if (journalStatus === "failed") {
    const retryPolicyCheck = hostRetryPolicyCheck(journal);
    if (retryPolicyCheck) {
      checks.push(retryPolicyCheck);
      if (retryPolicyCheck.outcome !== "passed") {
        return {
          ...base,
          action: "blocked",
          can_continue: false,
          resume_from: resumeFrom,
          reinvoke_host: false,
          reason: retryPolicyCheck.reason ?? "host_retry_policy_rejected",
        };
      }
    }
  }

  if (journalStatus === "failed" && Object.hasOwn(journal, "host_recovery")) {
    const sessionCheck = request.session_recovery_check;
    const normalizedCheck: TurnRecoveryCheck = sessionCheck?.kind === "host_session_binding"
      ? {
          kind: "host_session_binding",
          outcome: sessionCheck.outcome,
          ...(sessionCheck.reason ? { reason: sessionCheck.reason } : {}),
        }
      : {
          kind: "host_session_binding",
          outcome: "failed",
          reason: "binding_check_unavailable",
        };
    checks.push(normalizedCheck);
    if (normalizedCheck.outcome !== "passed") {
      return {
        ...base,
        action: "blocked",
        can_continue: false,
        resume_from: resumeFrom,
        reinvoke_host: false,
        reason: normalizedCheck.reason ?? "host_session_binding_rejected",
      };
    }
  }
  if (!resumeFrom) {
    return {
      ...base,
      action: "blocked",
      can_continue: false,
      resume_from: null,
      reinvoke_host: false,
      reason: "recovery_phase_unavailable",
    };
  }
  const preparedCheck = preparedEffectCheck(journal, resumeFrom);
  if (preparedCheck) checks.push(preparedCheck);
  return {
    ...base,
    action: "continue",
    can_continue: true,
    resume_from: resumeFrom,
    reinvoke_host: ["host_execute", "typed_result"].includes(resumeFrom),
    reason: preparedCheck
      ? "resolve_prepared_effect"
      : journalStatus === "scheduler_action_required"
        ? "resume_scheduler"
        : journalStatus === "failed"
          ? "retry_failed_phase"
          : "resume_in_progress",
  };
}

function projectRecoveryDecision(value: unknown): TurnRecoveryDecision | null {
  const decision = asObject(value);
  const action = decision.action;
  const checks = Array.isArray(decision.checks)
    ? decision.checks.map((item) => asObject(item))
    : [];
  if (
    decision.schema_version !== "loopx_turn_recovery_decision_v0" ||
    !["continue", "return_existing", "blocked"].includes(String(action)) ||
    typeof decision.can_continue !== "boolean" ||
    !(typeof decision.resume_from === "string" || decision.resume_from === null) ||
    typeof decision.reinvoke_host !== "boolean" ||
    typeof decision.reason !== "string" ||
    typeof decision.retry_failed !== "boolean"
  ) return null;
  return {
    schema_version: "loopx_turn_recovery_decision_v0",
    action: action as TurnRecoveryDecision["action"],
    can_continue: decision.can_continue,
    resume_from: decision.resume_from as string | null,
    reinvoke_host: decision.reinvoke_host,
    reason: decision.reason,
    retry_failed: decision.retry_failed,
    checks: checks.flatMap((check) => {
      if (
        ![
          "journal_consistency",
          "host_retry_policy",
          "host_session_binding",
          "prepared_effect_readback",
        ].includes(
          String(check.kind),
        ) ||
        !["passed", "failed", "required"].includes(String(check.outcome))
      ) return [];
      return [{
        kind: check.kind as TurnRecoveryCheck["kind"],
        outcome: check.outcome as TurnRecoveryCheck["outcome"],
        ...(typeof check.reason === "string" ? { reason: check.reason } : {}),
        ...(typeof check.step_kind === "string" ? { step_kind: check.step_kind } : {}),
      }];
    }),
  };
}

function projectRecoveryAudit(value: unknown): TurnRecoveryAudit | null {
  const audit = asObject(value);
  const planned = projectRecoveryDecision(audit.planned);
  const actual = asObject(audit.actual);
  if (
    audit.schema_version !== "loopx_turn_recovery_audit_v0" ||
    planned === null ||
    !["started", "finished"].includes(String(actual.status)) ||
    typeof actual.journal_status !== "string" ||
    !Array.isArray(actual.completed_phases) ||
    !actual.completed_phases.every((phase) => typeof phase === "string") ||
    !(typeof actual.host_invoked === "boolean" || actual.host_invoked === null)
  ) return null;
  return {
    schema_version: "loopx_turn_recovery_audit_v0",
    planned,
    actual: {
      status: actual.status as "started" | "finished",
      journal_status: actual.journal_status,
      completed_phases: [...actual.completed_phases],
      host_invoked: actual.host_invoked,
    },
  };
}

function validCodexRoleTokenUsage(value: unknown, sessions: JsonObject): boolean {
  if (value === null || typeof value !== "object" || Array.isArray(value)) return false;
  const fields = ["input_tokens", "output_tokens", "cached_input_tokens",
    "cache_write_input_tokens", "reasoning_output_tokens"];
  return Object.entries(value).every(([role, raw]) => {
    if (!Object.hasOwn(sessions, role)) return false;
    const tokens = asObject(raw);
    const inputs = tokens.input_tokens;
    const outputs = tokens.output_tokens;
    return typeof inputs === "number" && typeof outputs === "number"
      && (inputs > 0 || outputs > 0)
      && Object.entries(tokens).every(([field, count]) => fields.includes(field)
        && typeof count === "number" && Number.isSafeInteger(count) && count >= 0
        && (field !== "cached_input_tokens" || count <= inputs));
  });
}

function validCodexNativeCalls(value: unknown, sessions: JsonObject): boolean {
  if (value === null || typeof value !== "object" || Array.isArray(value)) return false;
  const calls = asObject(value);
  const controller = asObject(calls.controller), worker = asObject(calls.worker);
  const correcting = controller.receipt_correction === true;
  const validOrder = !Object.hasOwn(calls, "worker") ? !correcting && controller.sequence === 1
    : typeof worker.sequence === "number" && (correcting
      ? controller.sequence === worker.sequence + 2 && worker.returned === true
      : (controller.sequence === worker.sequence && controller.returned === true)
        || (controller.sequence === worker.sequence + 1 && worker.returned === true));
  return validOrder && Object.entries(calls).every(([role, raw]) => {
    const call = asObject(raw);
    return (role === "controller" || role === "worker")
      && Object.keys(call).length === (role === "controller" && correcting ? 4 : 3)
      && typeof call.sequence === "number" && Number.isSafeInteger(call.sequence) && call.sequence > 0
      && typeof call.input_sha256 === "string" && BARE_SHA256_PATTERN.test(call.input_sha256)
      && typeof call.returned === "boolean" && (!call.returned || Object.hasOwn(sessions, role));
  }) && (!Object.hasOwn(calls, "worker") || Object.hasOwn(sessions, "controller"))
    && Object.keys(sessions).every(role => Object.hasOwn(calls, role));
}

function validCodexRoleObservation(journal: JsonObject, plan: JsonObject): boolean {
  const host = asObject(plan.host);
  if (!Object.hasOwn(host, "codex_role_preview")) return !Object.hasOwn(journal, "codex_role_observation");
  if (host.kind !== "codex-cli" || host.execution_mode !== "isolated-headless"
      || typeof host.codex_role_preview !== "string" || !BARE_SHA256_PATTERN.test(host.codex_role_preview)) return false;
  const profile = host.codex_role_native_profile;
  const predecessor = host.codex_role_predecessor;
  const creation = host.codex_role_creation_binding;
  if (host.codex_role_operator_input !== undefined && (host.codex_role_operator_input !== true
      || (creation === undefined && plan.goal_ref === undefined))) return false;
  if (profile !== undefined && (typeof profile !== "string" || !BARE_SHA256_PATTERN.test(profile))) return false;
  if (creation !== undefined && (typeof profile !== "string" || typeof creation !== "string"
      || !BARE_SHA256_PATTERN.test(creation) || plan.goal_ref !== undefined)) return false;
  if (predecessor !== undefined && (typeof profile !== "string" || typeof predecessor !== "string"
      || (creation === undefined && plan.goal_ref === undefined)
      || !ENVELOPED_SHA256_PATTERN.test(predecessor) || predecessor === journal.turn_key)) return false;
  if (!Object.hasOwn(journal, "codex_role_observation")) return true;
  const observation = asObject(journal.codex_role_observation);
  const sessions = asObject(observation.sessions);
  const keys = Object.keys(sessions);
  const hasControllerInput = Object.hasOwn(observation, "controller_input_sha256");
  const hasWorkerInput = Object.hasOwn(observation, "worker_input_sha256");
  const hasUsage = Object.hasOwn(observation, "token_usage");
  const hasCalls = Object.hasOwn(observation, "native_calls");
  return Object.keys(observation).length === 2 + Number(hasControllerInput) + Number(hasWorkerInput) + Number(hasUsage) + Number(hasCalls)
    && observation.sessions !== null && typeof observation.sessions === "object" && !Array.isArray(observation.sessions)
    && (hasCalls ? (!hasControllerInput && !hasWorkerInput && validCodexNativeCalls(observation.native_calls, sessions))
      : Object.hasOwn(sessions, "controller"))
    && (!hasUsage || validCodexRoleTokenUsage(observation.token_usage, sessions))
    && (!hasCalls || !hasUsage || Object.values(asObject(observation.native_calls)).every(call => asObject(call).returned === true))
    && (!hasWorkerInput || (hasControllerInput
      && typeof observation.worker_input_sha256 === "string" && BARE_SHA256_PATTERN.test(observation.worker_input_sha256)))
    && (!hasControllerInput || (Object.hasOwn(sessions, "worker")
      && typeof observation.controller_input_sha256 === "string"
      && BARE_SHA256_PATTERN.test(observation.controller_input_sha256)))
    && Number.isSafeInteger(observation.attempt) && observation.attempt === 1
    && observation.attempt === journal.host_attempt_count
    && keys.every(role => (role === "controller" || role === "worker")
      && typeof sessions[role] === "string" && /^[^\x00\r\n]{1,256}$/.test(sessions[role]))
    && (!Object.hasOwn(sessions, "worker") || sessions.controller !== sessions.worker);
}

export function interpretTurnJournalEffect(
  request: TurnJournalInspectionRequest,
): TurnJournalEffect {
  if (request.schema_version !== "loopx_turn_journal_interpretation_request_v0") {
    throw new EffectRuntimeRequestError("Turn-journal interpretation request schema mismatch");
  }
  const journal = asObject(request.journal);
  const plan = asObject(journal.plan);
  let envelope = asObject(plan.turn_envelope);
  let workContractValid = true;
  let scopedIdentity: JsonObject | null | undefined;
  try {
      const tokens = sourceNumberTokens(journal, request.source_number_tokens)
        .filter(({path}) => path[0] === "plan" && path[1] === "work_contract")
        .map(({path, token}) => [path.slice(2), token]);
      // Current journals consume the same checked source as Host dispatch.
      // Keep transport/signature metadata, but derive execution fields from
      // its owner. Only historical absence retains adapter-only decoding.
      const checked = turnPlanWorkSource(plan, tokens);
      envelope = checked.work;
      scopedIdentity = checked.scopedIdentity;
  } catch (error) {
    if (!(error instanceof EffectRuntimeRequestError)) throw error;
    workContractValid = false;
  }
  const transaction = asObject(plan.transaction);
  const settlement = asObject(transaction.settlement_plan);
  const identity = asObject(settlement.identity);
  const hostResult = asObject(journal.host_result);
  const receipt = asObject(journal.receipt);
  const goalBinding = parseTurnJournalGoalBinding(journal);

  const [goalComplete, goalMatches] = identityState(
    [journal.goal_id, envelope.goal_id, identity.goal_id],
    [],
    request.goal_id,
  );
  const [ownerComplete, ownerMatches] = identityState(
    [envelope.agent_id, identity.agent_id],
    [],
    request.agent_id,
  );
  const [turnKeyComplete, turnKeyMatches] = identityState(
    [journal.turn_key, transaction.turn_key],
    [
      [Object.hasOwn(hostResult, "turn_key"), hostResult.turn_key],
      [Object.hasOwn(receipt, "turn_key"), receipt.turn_key],
    ],
    request.turn_key,
  );
  const [
    settlementIdentityValid,
    settlementTurnInstanceMatches,
    settlementBindingMatches,
  ] = typedSettlementIdentityState(envelope, transaction, settlement, identity, scopedIdentity);

  const violations: string[] = [];
  if (!workContractValid) violations.push("work_contract_invalid");
  if (!goalComplete) violations.push("goal_identity_missing");
  else if (!goalMatches) violations.push("goal_mismatch");
  if (goalBinding.kind === "invalid") {
    violations.push(goalBinding.violation);
  } else if (
    goalBinding.kind === "exact"
    && goalBinding.goal_ref.goal_id !== request.goal_id
  ) {
    violations.push("goal_ref_binding_mismatch");
  }
  if (!ownerComplete) violations.push("owner_identity_missing");
  else if (!ownerMatches) violations.push("owner_mismatch");
  if (!settlementIdentityValid) violations.push("settlement_identity_invalid");
  else if (!settlementTurnInstanceMatches) {
    violations.push("settlement_turn_instance_mismatch");
  }
  if (settlementIdentityValid && !settlementBindingMatches) {
    violations.push("settlement_binding_mismatch");
  }
  if (!turnKeyComplete) violations.push("turn_key_identity_missing");
  else if (!turnKeyMatches) violations.push("turn_key_mismatch");

  let completedPhases: string[] = [];
  let phasesFormOrderedPrefix = false;
  if (Array.isArray(journal.completed_phases)) {
    completedPhases = journal.completed_phases.map(stringifyPhase);
    const writeback = asObject(journal.writeback);
    const proof = writeback.quota_closeout != null || completedPhases.includes(blockedCloseout);
    const bound = proof ? settlementIdentityFromPlan(transaction).value : null;
    const verified = !!bound && journal.quota_spend == null && journal.terminal_closeout == null
      && journal.effect_attempts == null && completedPhases.includes("durable_writeback")
      && hasBlockedCloseout(bound, hostResult, writeback);
    phasesFormOrderedPrefix = (!proof || verified) && completedPhases.every(
      (phase, index) => (verified && transactionPhases[index] === "quota_spend"
        ? blockedCloseout : transactionPhases[index]) === phase,
    );
    if (!phasesFormOrderedPrefix) {
      violations.push("completed_phases_not_ordered_prefix");
    }
  } else {
    violations.push("completed_phases_invalid");
  }

  const journalStatus = journal.status ? String(journal.status) : "";
  const statusViolation = journalPhaseViolation(
    journalStatus, completedPhases,
    typeof receipt.failed_phase === "string" ? receipt.failed_phase : null,
  );
  if (statusViolation !== null) violations.push("journal_status_phase_mismatch");
  const roleObservationValid = validCodexRoleObservation(journal, plan);
  if (!roleObservationValid) violations.push("codex_role_observation_invalid");
  const tombstoneRetained = ["committed", "stopped", "failed"].includes(
    journalStatus,
  );
  if (["in_progress", "scheduler_action_required"].includes(journalStatus)) {
    violations.push("journal_not_terminal");
  } else if (!tombstoneRetained) {
    violations.push("journal_status_unsupported");
  }

  const lineageConsistent =
    workContractValid &&
    goalMatches &&
    goalBinding.kind !== "invalid" &&
    (
      goalBinding.kind !== "exact"
      || goalBinding.goal_ref.goal_id === request.goal_id
    ) &&
    ownerMatches &&
    settlementIdentityValid &&
    settlementTurnInstanceMatches &&
    settlementBindingMatches &&
    turnKeyMatches &&
    phasesFormOrderedPrefix &&
    supportedJournalStatuses.has(journalStatus) && statusViolation === null;
  const attemptViolation = preparedAttemptViolation(journal, {
    status: journalStatus,
    completedPhases,
    effectId: settlementIdentityFromPlan(transaction).value?.effect_id ?? "",
  });
  if (attemptViolation) violations.push(attemptViolation.code);
  const replayLegal = violations.length === 0;
  const journalConsistent = lineageConsistent && roleObservationValid && attemptViolation === null;
  const decision = replayLegal ? "replay_legal" : "replay_blocked";
  const turnRecoveryDecision = recoveryDecision(
    request,
    journal,
    completedPhases,
    journalStatus,
    journalConsistent,
  );
  return {
    request: {
      kind: "turn_journal",
      source: "turn_journal",
      goal_id: request.goal_id,
      agent_id: request.agent_id,
      capabilities: [],
      context: {
        replay_legal: replayLegal,
        goal_matches: goalMatches,
        owner_matches: ownerMatches,
        turn_key_matches: turnKeyMatches,
        phases_form_ordered_prefix: phasesFormOrderedPrefix,
        journal_status: journalStatus,
        tombstone_retained: tombstoneRetained,
        completed_phases: completedPhases,
        violations,
        journal_consistent: journalConsistent,
        recovery_decision: turnRecoveryDecision,
        last_recovery: projectRecoveryAudit(journal.recovery_audit),
        recorded_effects: recordedTurnEffects(
          journal, completedPhases, lineageConsistent, attemptViolation === null,
        ),
      },
    },
    interpretation: {
      route: "turn_journal_replay",
      obligation: "observe_fenced_replay",
      interaction_mode: "read_only",
      capability_action: null,
      cadence_class: null,
    },
    observation: {
      decision,
      should_run: false,
      recommended_action: replayLegal
        ? "Retain the terminal Turn journal tombstone."
        : "Inspect the structured Turn journal violations before replay.",
      action_portfolio: null,
      planning_horizon: null,
      protocol_summary: replayLegal
        ? "Turn journal replay is legal and effect-free."
        : `Turn journal replay is blocked by ${violations.length} structured violation(s).`,
    },
    next_effect: {
      cli_actions: [],
      execution_mode: null,
      scheduler_action: null,
      cadence_class: null,
      ack_cli_args: [],
      failure_cli_args: [],
    },
  };
}

export function projectTurnJournalInspection(
  turn: TurnJournalEffect,
): TurnJournalInspection {
  const context = turn.request.context;
  return {
    ok: true,
    schema_version: TURN_JOURNAL_INSPECTION_SCHEMA_VERSION,
    decision: turn.observation.decision,
    journal_status: context.journal_status,
    replay_legal: context.replay_legal,
    goal_matches: context.goal_matches,
    owner_matches: context.owner_matches,
    turn_key_matches: context.turn_key_matches,
    phases_form_ordered_prefix: context.phases_form_ordered_prefix,
    completed_phases: context.completed_phases,
    tombstone_retained: context.tombstone_retained,
    violations: context.violations,
    journal_consistent: context.journal_consistent,
    recovery_decision: context.recovery_decision,
    last_recovery: context.last_recovery,
    recorded_effects: context.recorded_effects,
    effects: [],
  };
}

export function interpretTurnJournal(
  request: TurnJournalInspectionRequest,
): TurnJournalInspection {
  const result = projectTurnJournalInspection(interpretTurnJournalEffect(request));
  const host = asObject(asObject(request.journal.plan).host);
  if (result.journal_consistent && Object.hasOwn(host, "codex_role_preview")) {
    result.codex_role_configuration = resolveCodexRoleConfiguration(
      host.codex_role_predecessor, null, host.codex_role_operator_input,
    );
  }
  return result;
}
