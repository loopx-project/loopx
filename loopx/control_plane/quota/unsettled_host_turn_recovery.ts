/**
 * Prior-host-Turn closeout recovery.
 *
 * One must-attempt heartbeat Turn can leave the goal without a legal closeout
 * receipt. Whether that happened, which closeout is accepted, and what the
 * recovery obligation is are domain decisions; they live here so the Python
 * caller resolves registry/source paths and projects the typed result back
 * into the existing public payload.
 *
 * The transaction is two requests around one real Python provider: a
 * fail-closed preflight that reads the persisted receipts and the settlement
 * readback and names the exact prior Turn whose bound facts the caller must
 * resolve, then a native exact Todo read and reduction. A prior Turn
 * whose settlement already validates is answered by the preflight, so the
 * caller reads no bound facts for it.
 */
import {settlementIdentity, type JsonObject} from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import {
  jsonObject,
  requireJsonObject,
  requireNonEmptyString,
} from "../runtime_decode.ts";
import {
  committedGoalHeartbeatReceiptsFromSnapshot,
  readGoalRolloutEventSnapshot,
} from "../rollout_receipt_log.ts";
import {parseTodoTimestampMicros} from "../runtime_timestamp.ts";
import {autoArchiveCooldownElapsed} from "./side_effect_free_turn_archival_record.ts";
import { isCommittedMonitorPollEffect } from "./settlement_phase.ts";
import {
  normalizeHeartbeatReplanObligationId,
  normalizeHeartbeatTodoId,
  optionalHeartbeatString,
  type HeartbeatReceiptBinding,
} from "./heartbeat_receipt_identity.ts";
import {
  awaitingQuotaSpend,
  candidateReadbackBinding,
  MISSING_RECEIPT_NAMES,
  archivalDispatchConflict,
  assessCloseoutReceipts,
  selectCloseoutCandidates,
  type PriorHostTurnCloseoutCandidate,
} from "./prior_turn_closeout.ts";
import {
  committedMonitorPollFromSnapshot,
  indexedEvents,
  QUOTA_SETTLEMENT_READBACK_REQUEST_SCHEMA,
  readAdmittedQuotaSettlementFromSnapshot,
  readQuotaSettlementSnapshot,
} from "./settlement_readback.ts";
import {
  parseQuotaAccountingOwner,
  quotaOwnerOwnsProjection,
  withBorrowedQuotaAccountingOwner,
  withQuotaAccountingOwner,
  type QuotaAccountingOwner,
} from "./source_admission.ts";

export const PRIOR_HOST_TURN_CLOSEOUT_PREFLIGHT_REQUEST_SCHEMA =
  "loopx_prior_host_turn_closeout_preflight_request_v0";
export const PRIOR_HOST_TURN_CLOSEOUT_PREFLIGHT_RESULT_SCHEMA =
  "loopx_prior_host_turn_closeout_preflight_result_v0";
export const UNSETTLED_HOST_TURN_RECOVERY_REQUEST_SCHEMA =
  "loopx_prior_host_turn_recovery_request_v0";
export const UNSETTLED_HOST_TURN_RECOVERY_READ_REQUEST_SCHEMA =
  "loopx_prior_host_turn_recovery_read_request_v0";
export const UNSETTLED_HOST_TURN_RECOVERY_RESULT_SCHEMA =
  "loopx_prior_host_turn_recovery_result_v0";
export const UNSETTLED_HOST_TURN_RECOVERY_SCHEMA_VERSION =
  "unsettled_host_turn_recovery_v0";
export const RECOVERY_ADMISSION_LIMIT = 3;
export const RECOVERY_ADMISSION_CHECKPOINT_SCHEMA = "unsettled_recovery_admission_v0";

export interface RecoveryAdmissionCheckpoint extends JsonObject {
  recovery_checkpoint_schema: typeof RECOVERY_ADMISSION_CHECKPOINT_SCHEMA;
  recovery_owed_turn_id: string;
  recovery_binding_kind: PriorHostTurnCloseoutCandidate["binding_kind"];
  recovery_binding_id: string;
  recovery_effect_id: string | null;
  recovery_missing_writeback: boolean;
  recovery_missing_spend: boolean;
  recovery_owner_action_id: string | null;
}

const MONITOR_TASK_CLASS = "continuous_monitor";
const SETTLED_LIFECYCLE_STATUSES = ["done", "blocked", "deferred"] as const;

export const ACCEPTED_CLOSEOUTS = [
  "validated_writeback_and_quota_spend",
  "typed_blocked_writeback_no_spend",
  "capability_duty_retired_no_spend",
  "exact_committed_quota_monitor_poll",
  "typed_external_wait_with_runnable_successor",
  "typed_blocker_or_lifecycle_transition",
] as const;
export type AcceptedCloseout = (typeof ACCEPTED_CLOSEOUTS)[number];

interface PreflightRequest {
  observedMicros: bigint | null;
  runtime_root: string;
  goal_id: string;
  agent_id: string;
  exclude_turn_instance_id: string | null;
  progress_todo_id: string | null;
  inspect_current_execution_loss: boolean;
  owner: QuotaAccountingOwner;
  owner_projection: JsonObject;
  owner_action_id: string | null;
  borrow_source_admission: boolean;
}

function decodePreflightRequest(value: unknown): PreflightRequest {
  const request = requireJsonObject(value, "prior host Turn closeout preflight request");
  if (request.schema_version !== PRIOR_HOST_TURN_CLOSEOUT_PREFLIGHT_REQUEST_SCHEMA) {
    throw new EffectRuntimeRequestError(
      "Prior host Turn closeout preflight request schema mismatch",
    );
  }
  const runtimeRoot = requireNonEmptyString(request.runtime_root, "runtime_root");
  const goalId = requireNonEmptyString(request.goal_id, "goal_id");
  const owner = parseQuotaAccountingOwner({
    goalRefValue: request.goal_ref,
    sourceAdmissionValue: request.source_admission,
    runtimeRoot,
    goalId,
  });
  if (request.borrow_source_admission !== undefined && typeof request.borrow_source_admission !== "boolean") {
    throw new EffectRuntimeRequestError("borrow_source_admission must be a boolean");
  }
  if (request.borrow_source_admission === true && owner.kind !== "exact_source") {
    throw new EffectRuntimeRequestError("borrow_source_admission requires exact source admission");
  }
  if (request.inspect_current_execution_loss !== undefined && typeof request.inspect_current_execution_loss !== "boolean") {
    throw new EffectRuntimeRequestError("inspect_current_execution_loss must be a boolean");
  }
  return {
    runtime_root: runtimeRoot,
    observedMicros: typeof request.observed_at === "string" ? parseTodoTimestampMicros(request.observed_at, true) : null,
    inspect_current_execution_loss: request.inspect_current_execution_loss === true,
    goal_id: goalId,
    agent_id: requireNonEmptyString(request.agent_id, "agent_id"),
    progress_todo_id: optionalHeartbeatString(request.progress_todo_id),
    exclude_turn_instance_id: optionalHeartbeatString(
      request.exclude_turn_instance_id,
    ),
    owner_action_id: optionalHeartbeatString(request.owner_action_id),
    borrow_source_admission: request.borrow_source_admission === true,
    owner,
    owner_projection: owner.kind === "alias"
      ? {}
      : {
        goal_ref: requireJsonObject(request.goal_ref, "goal_ref"),
        source_admission: requireJsonObject(
          request.source_admission,
          "source_admission",
        ),
      },
  };
}

function admissionCheckpoint(
  selected: PriorHostTurnCloseoutCandidate,
  missingReceipts: string[],
  ownerActionId: string | null,
): RecoveryAdmissionCheckpoint {
  return {
    recovery_checkpoint_schema: RECOVERY_ADMISSION_CHECKPOINT_SCHEMA,
    recovery_owed_turn_id: selected.prior_turn_instance_id,
    recovery_binding_kind: selected.binding_kind,
    recovery_binding_id: selected.binding_id,
    recovery_effect_id: selected.settlement_effect_id,
    recovery_missing_writeback: missingReceipts.includes(MISSING_RECEIPT_NAMES[0]),
    recovery_missing_spend: missingReceipts.includes(MISSING_RECEIPT_NAMES[1]),
    recovery_owner_action_id: ownerActionId,
  };
}

function recoveryAdmissions(
  receipts: readonly JsonObject[],
  selected: PriorHostTurnCloseoutCandidate,
  missingReceipts: string[],
  request: PreflightRequest,
): JsonObject {
  const checkpoint = admissionCheckpoint(selected, missingReceipts, request.owner_action_id);
  const admittedTurns = new Set<string>();
  let ownerActionId = request.owner_action_id;
  let ownerEpochObserved = ownerActionId !== null;
  for (const event of [...receipts].reverse()) {
    const details = jsonObject(event.details);
    if (details?.recovery_checkpoint_schema !== RECOVERY_ADMISSION_CHECKPOINT_SCHEMA ||
        details.should_run !== true || event.run_id === request.exclude_turn_instance_id) continue;
    if (details.recovery_owed_turn_id !== selected.prior_turn_instance_id ||
        details.recovery_binding_kind !== selected.binding_kind ||
        details.recovery_binding_id !== selected.binding_id ||
        details.recovery_effect_id !== selected.settlement_effect_id) continue;
    if (typeof details.recovery_missing_writeback !== "boolean" ||
        typeof details.recovery_missing_spend !== "boolean") {
      throw new EffectRuntimeRequestError("recovery admission checkpoint has no missing-receipt snapshot");
    }
    if (!ownerEpochObserved) {
      ownerActionId = optionalHeartbeatString(details.recovery_owner_action_id);
      ownerEpochObserved = true;
    }
    if (details.recovery_owner_action_id !== ownerActionId) break;
    // Only receipt progress resets this debt; other owed identities and fresh
    // host Turn ids cannot erase its unchanged admissions.
    if ((details.recovery_missing_writeback && !checkpoint.recovery_missing_writeback) ||
        (details.recovery_missing_spend && !checkpoint.recovery_missing_spend)) break;
    admittedTurns.add(requireNonEmptyString(event.run_id, "recovery admission run_id"));
  }
  return {count: admittedTurns.size, owner_action_id: ownerActionId,
    checkpoint: {...checkpoint, recovery_owner_action_id: ownerActionId}};
}

function settlementReadbackRequest(
  request: PreflightRequest,
  candidate: PriorHostTurnCloseoutCandidate,
): JsonObject {
  return {
    schema_version: QUOTA_SETTLEMENT_READBACK_REQUEST_SCHEMA,
    runtime_root: request.runtime_root,
    goal_id: request.goal_id,
    agent_id: request.agent_id,
    ...candidateReadbackBinding(candidate),
    infer_turn_instance_id: false,
    allow_unbound_binding: false,
    ...request.owner_projection,
  };
}

/**
 * Fail-closed preflight for the prior-host-Turn closeout transaction.
 *
 * It reads the persisted guards itself, so the caller ships a runtime path and
 * an identity instead of a whole rollout log, and it validates the selected
 * Turn's settlement so a Turn that already settled never makes the caller read
 * bound facts.
 */
async function preflightPriorHostTurnCloseoutForOwner(
  request: PreflightRequest,
): Promise<JsonObject> {
  const rolloutSnapshot = await readGoalRolloutEventSnapshot(
    request.runtime_root,
    request.goal_id,
  );
  const receipts = committedGoalHeartbeatReceiptsFromSnapshot(
    rolloutSnapshot,
    request.goal_id,
    request.agent_id,
  )?.filter((event) =>
    quotaOwnerOwnsProjection(request.owner, event.goal_ref)
  );
  const prior = selectCloseoutCandidates(
    receipts ?? [],
    request.goal_id,
    request.agent_id,
    request.exclude_turn_instance_id,
    { progressTodoId: request.progress_todo_id, inspectRunOnceWritebacks: true },
  );
  // Ordinary prior-Turn selection excludes the replaying Turn and all its
  // successors. Preserve prior debt precedence, then inspect the replaying
  // Turn for a proven lost lease.
  if (request.inspect_current_execution_loss && request.exclude_turn_instance_id) {
    const boundReceipts = receipts?.filter(event => event.run_id === request.exclude_turn_instance_id) ?? [];
    const bound = selectCloseoutCandidates(boundReceipts, request.goal_id, request.agent_id, null);
    prior.candidates.push(...bound.candidates);
    prior.turnsValidated += bound.turnsValidated;
  }
  const {candidates, turnsValidated} = prior;
  // Resolve one snapshot on the first candidate. The empty path needs only
  // the guard log, and unwritten replans may all drop out after validation.
  let settlementSnapshot: Awaited<ReturnType<typeof readQuotaSettlementSnapshot>> | undefined;
  let newestSettledTurn: string | null = null;
  let newestAcceptedCloseout: AcceptedCloseout = "validated_writeback_and_quota_spend";
  const closeoutScope = {runtimeRoot: request.runtime_root, goalId: request.goal_id, agentId: request.agent_id};
  for (const check of candidates) {
    const selected = check.candidate;
    settlementSnapshot ??= await readQuotaSettlementSnapshot(
      request.runtime_root, request.goal_id, rolloutSnapshot,
    );
    const readback = readAdmittedQuotaSettlementFromSnapshot(
      settlementReadbackRequest(request, selected),
      settlementSnapshot,
      {includeOriginalPreparedReceipt: true, priorCloseout: true},
    );
    const closeout = assessCloseoutReceipts(readback, check, closeoutScope, { confirmResumeJournal: true });
    if (closeout === undefined) continue;
    const currentTurn = selected.prior_turn_instance_id === request.exclude_turn_instance_id;
    if (closeout === null) {
      if (currentTurn) continue;
      // A newer settled Turn cannot hide an older missing closeout. Keep
      // scanning in persisted newest-first order until the first unsettled
      // candidate is found.
      newestSettledTurn ??= selected.prior_turn_instance_id;
      if (newestSettledTurn === selected.prior_turn_instance_id) {
        const progress = jsonObject(readback.progress);
        if (progress?.closeout_kind === "typed_blocked_writeback_no_spend" || progress?.closeout_kind === "capability_duty_retired_no_spend") {
          newestAcceptedCloseout = progress.closeout_kind;
        }
      }
      continue;
    }
    const { missingReceipts, resumeJournalConfirmed } = closeout;
    const identity = settlementIdentity({
      goal_id: request.goal_id, agent_id: request.agent_id, ...candidateReadbackBinding(selected),
    });
    let executionLoss: JsonObject | null = null;
    const original = jsonObject(readback.original_prepared_receipt);
    const openWithoutEffects = missingReceipts.length === 2 && readback.replay_phase === "open"
      && readback.writeback_run == null && readback.writeback_event == null
      && readback.spend_run == null && readback.spend_event == null
      && readback.completion_event == null && readback.supersede_event == null;
    if (original && selected.binding_kind === "todo" && openWithoutEffects) {
      const {observeFencedExecution} = await import("./execution_loss_closeout.ts");
      executionLoss = await observeFencedExecution(request.runtime_root, identity, original);
    }
    if (currentTurn && !executionLoss) continue;
    const monitorPoll = selected.binding_kind === "todo"
      ? committedMonitorPollFromSnapshot(settlementSnapshot, identity, request.owner) : null;
    const recordedAt = jsonObject(readback.heartbeat_receipt)?.recorded_at;
    const archivalSideEffectFree = openWithoutEffects
      && !resumeJournalConfirmed && monitorPoll === null
      && archivalDispatchConflict(request.runtime_root, indexedEvents(
        settlementSnapshot, identity.goal_id, identity.agent_id, identity.turn_instance_id,
      ), identity, request.owner) === null;
    return {
      schema_version: PRIOR_HOST_TURN_CLOSEOUT_PREFLIGHT_RESULT_SCHEMA,
      status: "candidate",
      committed_monitor_poll: monitorPoll === null ? null : {
        effect_id: jsonObject(monitorPoll.quota_monitor_poll_commit)!.effect_id,
      },
      turns_validated: turnsValidated,
      candidate: resumeJournalConfirmed
        ? { ...selected, resume_turn_instance_id: selected.prior_turn_instance_id }
        : selected,
      missing_receipts: missingReceipts,
      recovery_admissions: { ...recoveryAdmissions(receipts ?? [], selected, missingReceipts, request),
        ...(executionLoss === null ? {} : {execution_loss: executionLoss}) },
      archival_eligibility: {
        side_effect_free: archivalSideEffectFree,
        prior_recorded_at: optionalHeartbeatString(recordedAt),
        ...(request.observedMicros === null ? {} : {
          auto_stale_turn: archivalSideEffectFree && autoArchiveCooldownElapsed(recordedAt, request.observedMicros),
        }),
      },
    };
  }
  return {
    schema_version: PRIOR_HOST_TURN_CLOSEOUT_PREFLIGHT_RESULT_SCHEMA,
    status: "none",
    turns_validated: turnsValidated,
    ...(newestSettledTurn === null ? {reason: "no_prior_turn_requires_closeout"} : {
      reason: "prior_turn_settlement_validated",
      prior_turn_instance_id: newestSettledTurn,
      accepted_closeout: newestAcceptedCloseout,
    }),
  };
}

export async function preflightPriorHostTurnCloseout(
  value: unknown,
): Promise<JsonObject> {
  const request = decodePreflightRequest(value);
  const withOwner = request.borrow_source_admission ? withBorrowedQuotaAccountingOwner : withQuotaAccountingOwner;
  return await withOwner(
    request.owner,
    async () => preflightPriorHostTurnCloseoutForOwner(request),
  );
}

function decodeCandidate(value: unknown): PriorHostTurnCloseoutCandidate {
  const raw = requireJsonObject(value, "prior host Turn recovery candidate");
  const bindingKind = raw.binding_kind;
  if (bindingKind !== "todo" && bindingKind !== "autonomous_replan") {
    throw new EffectRuntimeRequestError(
      "prior host Turn recovery candidate binding_kind is unsupported",
    );
  }
  const bindingId = requireNonEmptyString(raw.binding_id, "candidate.binding_id");
  if (bindingKind === "todo" && normalizeHeartbeatTodoId(bindingId) !== bindingId) {
    throw new EffectRuntimeRequestError(
      "prior host Turn recovery candidate Todo binding is not a legal Todo id",
    );
  }
  if (
    bindingKind === "autonomous_replan" &&
    normalizeHeartbeatReplanObligationId(bindingId) !== bindingId
  ) {
    throw new EffectRuntimeRequestError(
      "prior host Turn recovery candidate autonomous replan binding is malformed",
    );
  }
  const settlementEffectId = optionalHeartbeatString(raw.settlement_effect_id);
  if (raw.admitted_replan !== undefined &&
      (raw.admitted_replan !== true || settlementEffectId === null)) {
    throw new EffectRuntimeRequestError(
      "prior host Turn recovery candidate has an invalid autonomous replan fact",
    );
  }
  if (raw.admitted_todo_replan !== undefined &&
      (raw.admitted_todo_replan !== true || bindingKind !== "todo" || settlementEffectId === null)) {
    throw new EffectRuntimeRequestError(
      "prior host Turn recovery candidate has an invalid Todo-bound replan fact",
    );
  }
  const priorInstance = requireNonEmptyString(raw.prior_turn_instance_id, "candidate.prior_turn_instance_id");
  if (raw.resume_turn_instance_id !== undefined && raw.resume_turn_instance_id !== priorInstance) {
    throw new EffectRuntimeRequestError("prior host Turn recovery journal must name the same Turn instance");
  }
  return {
    prior_turn_instance_id: priorInstance,
    ...(raw.resume_turn_instance_id === priorInstance ? { resume_turn_instance_id: priorInstance } : {}),
    event_id: optionalHeartbeatString(raw.event_id),
    binding_kind: bindingKind,
    binding_id: bindingId,
    settlement_effect_id: settlementEffectId,
    ...(
      raw.admitted_replan === true || raw.admitted_todo_replan === true
        ? {admitted_replan: true as const}
        : {}
    ),
    ...(raw.admitted_todo_replan === true ? {admitted_todo_replan: true as const} : {}),
  };
}

interface CandidateTodoFacts {
  task_class: string;
  status: string;
  has_resume_when: boolean;
  has_successor_todo_ids: boolean;
  target_key: string | null;
  cadence: string | null;
}

function decodeTodoFacts(value: unknown): CandidateTodoFacts | null {
  if (value === null || value === undefined) return null;
  const raw = requireJsonObject(value, "prior host Turn recovery bound Todo");
  if (
    typeof raw.has_resume_when !== "boolean" ||
    typeof raw.has_successor_todo_ids !== "boolean"
  ) {
    throw new EffectRuntimeRequestError(
      "prior host Turn recovery Todo must declare its retained wait shape",
    );
  }
  return {
    task_class: typeof raw.task_class === "string" ? raw.task_class : "",
    // The lifecycle verdict reads the persisted status verbatim; trimming here
    // would accept a value the legacy projection never accepted.
    status: typeof raw.status === "string" ? raw.status : "",
    has_resume_when: raw.has_resume_when,
    has_successor_todo_ids: raw.has_successor_todo_ids,
    target_key: optionalHeartbeatString(raw.target_key),
    cadence: optionalHeartbeatString(raw.cadence),
  };
}

interface BindingFacts {
  read: boolean;
  todo: CandidateTodoFacts | null;
  committedMonitorPoll: JsonObject | null;
}

function decodeBindingFacts(value: unknown): BindingFacts {
  const raw = requireJsonObject(value, "prior host Turn recovery binding facts");
  if (raw.status === "not_read") {
    return { read: false, todo: null, committedMonitorPoll: null };
  }
  if (raw.status !== "read") {
    throw new EffectRuntimeRequestError(
      "prior host Turn recovery binding facts status is unsupported",
    );
  }
  return {
    read: true,
    todo: decodeTodoFacts(raw.todo ?? null),
    committedMonitorPoll: jsonObject(raw.committed_monitor_poll) ?? null,
  };
}

/**
 * Decode the checkpointed missing-receipt list the preflight produced.
 *
 * The names are the closeout policy's own vocabulary, so an unknown or
 * reordered list is a caller error rather than something to normalize silently.
 */
function decodeMissingReceipts(value: unknown): string[] {
  if (!Array.isArray(value)) {
    throw new EffectRuntimeRequestError("missing_receipts must be an array");
  }
  const expected = MISSING_RECEIPT_NAMES.filter((name) => value.includes(name));
  if (
    expected.length === 0 ||
    expected.length !== value.length ||
    expected.some((name, index) => name !== value[index])
  ) {
    throw new EffectRuntimeRequestError(
      "missing_receipts must be the closeout receipts this transaction names, in order",
    );
  }
  return [...expected];
}

function acceptedLifecycleCloseout(todo: CandidateTodoFacts | null): AcceptedCloseout | null {
  if (todo === null) return null;
  if (
    todo.status === "open" &&
    todo.has_resume_when &&
    todo.has_successor_todo_ids
  ) {
    return "typed_external_wait_with_runnable_successor";
  }
  const settled = (SETTLED_LIFECYCLE_STATUSES as readonly string[]).includes(
    todo.status,
  );
  return settled ? "typed_blocker_or_lifecycle_transition" : null;
}

type RecoveryRepair = "monitor_poll" | "resume_prior_turn" | "lifecycle" | "execution_loss_closeout";

function recoveryRepair(
  bindingKind: HeartbeatReceiptBinding["binding_kind"],
  todo: CandidateTodoFacts | null,
): RecoveryRepair {
  if (bindingKind !== "todo") return "lifecycle";
  if (todo?.task_class === MONITOR_TASK_CLASS) return "monitor_poll";
  if (todo === null) return "lifecycle";
  // Missing receipts do not prove an external dependency. Re-enter
  // the original guard to recheck eligibility and retain its settlement id.
  // This is a recovery route, never an accepted closeout or delivery grant.
  return todo.task_class === "advancement_task" && todo.status === "open" &&
      !todo.has_resume_when
    ? "resume_prior_turn"
    : "lifecycle";
}

function recoveryObligation(
  repair: RecoveryRepair,
  bindingId: string,
): JsonObject {
  const obligation = repair === "resume_prior_turn"
    ? "reenter_original_guard_then_settle"
    : "author_typed_closeout_then_continue_successor";
  return {
    lane: "control_plane_recovery",
    next_lane: "advancement_task",
    obligation,
    contract: "repair_prior_turn_closeout",
    contract_obligation: obligation,
    must_attempt_work: true,
    delivery_allowed: false,
    notify: "DONT_NOTIFY",
    spend_policy: "no spend for the recovery transition",
    reason_code: "unsettled_host_turn",
    reason: "a prior must-attempt heartbeat has no legal closeout receipt",
    recommendation_reason: "prior must-attempt host Turn is missing a legal closeout",
    unsettled_reason: "prior must-attempt host Turn remains unsettled",
    recommended_action: repair === "resume_prior_turn"
      ? `Recover prior unsettled host Turn for ${bindingId}; re-enter its original ` +
        "guard, inspect existing effects, then resume and settle verified work under " +
        "that identity before rerunning the current Turn; do not invent an external wait"
      : repair === "monitor_poll"
      ? `Recover prior unsettled host Turn for ${bindingId}; record a verified ` +
        "original observation with monitor-poll, or use the original identity for " +
        "typed blocked writeback if observation is unavailable; never invent a " +
        "result hash. Then rerun the current Turn and continue eligible work"
      : `Recover prior unsettled host Turn for ${bindingId}; use a typed ` +
        "lifecycle observation, then rerun quota and continue eligible work",
    repair,
  };
}

/**
 * Reduce the selected prior Turn to its closeout verdict.
 *
 * The accepted closeout order is policy: a validated settlement wins, then an
 * exactly committed monitor-poll closeout, then a typed lifecycle transition.
 * For an admitted autonomous replan, a verified writeback keeps its debit
 * obligation under either the legacy Todo binding or the canonical replan
 * obligation binding. Ordinary lifecycle closeouts retain their existing
 * meaning.
 */
/** Keep lifecycle evidence inside the canonical read owner, independent of display caps. */
export async function readUnsettledHostTurnRecovery(value: unknown): Promise<JsonObject> {
  const request = requireJsonObject(value, "prior host Turn recovery read request");
  if (request.schema_version !== UNSETTLED_HOST_TURN_RECOVERY_READ_REQUEST_SCHEMA ||
      Object.hasOwn(request, "binding_facts")) {
    throw new EffectRuntimeRequestError("Prior host Turn recovery read request schema mismatch");
  }
  const goalId = requireNonEmptyString(request.goal_id, "goal_id");
  requireNonEmptyString(request.agent_id, "agent_id");
  const selected = decodeCandidate(request.candidate);
  decodeMissingReceipts(request.missing_receipts);
  let todo: JsonObject | null = null;
  if (selected.binding_kind === "todo") {
    const {readTodo, TODO_READ_REQUEST} = await import("../todos/read_projection.ts");
    const {taskClass} = await import("../todos/read_codec.ts");
    const source = requireJsonObject(request.todo_source, "bound Todo source");
    const runtimeRoot = requireNonEmptyString(source.runtime_root, "runtime_root");
    const now = new Date();
    const read = await readTodo({schema_version: TODO_READ_REQUEST, kind: "query",
      source: {runtime_root: runtimeRoot, goal_id: goalId},
      rollout_events: [], rollout_event_source: {runtime_root: runtimeRoot, goal_id: goalId},
      observed_at: now.getTime() / 1000, evaluated_at: now.toISOString(),
      query: {goal_id: goalId, role: "agent", status: null, todo_id: selected.binding_id,
        agent_id: null, limit: null, read_scope: "active", thin: false, json_references: false,
        state_file: requireNonEmptyString(source.state_file, "state_file"), project: source.project ?? null}});
    if (read.rejection) throw new EffectRuntimeRequestError(
      requireNonEmptyString(requireJsonObject(read.rejection, "Todo rejection").message, "Todo rejection message"));
    if (!read.payload) return {schema_version: UNSETTLED_HOST_TURN_RECOVERY_RESULT_SCHEMA,
      status: "todo_unavailable", canonical: requireJsonObject(read.canonical, "canonical Todo failure")};
    const item = jsonObject(requireJsonObject(read.payload, "Todo read payload").todo);
    if (item?.todo_id === selected.binding_id) todo = {
      task_class: taskClass(item), status: String(item.status || ""),
      has_resume_when: Boolean(item.resume_when),
      has_successor_todo_ids: Array.isArray(item.successor_todo_ids) && item.successor_todo_ids.length > 0,
      target_key: String(item.target_key || "").trim() || null,
      cadence: String(item.cadence || "").trim() || null,
    };
  }
  return reduceUnsettledHostTurnRecovery({...request, schema_version: UNSETTLED_HOST_TURN_RECOVERY_REQUEST_SCHEMA,
    binding_facts: {status: "read", todo, committed_monitor_poll: request.committed_monitor_poll}});
}

export function reduceUnsettledHostTurnRecovery(value: unknown): JsonObject {
  const request = requireJsonObject(value, "prior host Turn recovery request");
  if (request.schema_version !== UNSETTLED_HOST_TURN_RECOVERY_REQUEST_SCHEMA) {
    throw new EffectRuntimeRequestError(
      "Prior host Turn recovery request schema mismatch",
    );
  }
  const goalId = requireNonEmptyString(request.goal_id, "goal_id");
  const agentId = requireNonEmptyString(request.agent_id, "agent_id");
  const selected = decodeCandidate(request.candidate);
  const missingReceipts = decodeMissingReceipts(request.missing_receipts);

  const bindingFacts = decodeBindingFacts(request.binding_facts);
  if (!bindingFacts.read) {
    // A caller that skipped the bound-Todo read cannot be given a verdict: the
    // monitor-poll and lifecycle closeouts are exactly what that read proves.
    throw new EffectRuntimeRequestError(
      "prior host Turn recovery requires its bound Todo facts once the preflight named it as a closeout candidate",
    );
  }
  const todo = bindingFacts.todo;
  const committedEffectId = bindingFacts.committedMonitorPoll === null
    ? null
    : optionalHeartbeatString(bindingFacts.committedMonitorPoll.effect_id);
  if (
    selected.binding_kind === "todo" &&
    todo?.task_class === MONITOR_TASK_CLASS &&
    committedEffectId !== null &&
    isCommittedMonitorPollEffect(committedEffectId, {
      goal_id: goalId,
      agent_id: agentId,
      turn_instance_id: selected.prior_turn_instance_id,
      todo_id: selected.binding_id,
    })
  ) {
    return {
      schema_version: UNSETTLED_HOST_TURN_RECOVERY_RESULT_SCHEMA,
      status: "none",
      prior_turn_instance_id: selected.prior_turn_instance_id,
      accepted_closeout: "exact_committed_quota_monitor_poll",
    };
  }

  const replanSpendOwed = selected.admitted_replan === true && awaitingQuotaSpend(missingReceipts);
  const lifecycleCloseout = replanSpendOwed ? null : acceptedLifecycleCloseout(todo);
  if (lifecycleCloseout !== null) {
    return {
      schema_version: UNSETTLED_HOST_TURN_RECOVERY_RESULT_SCHEMA,
      status: "none",
      prior_turn_instance_id: selected.prior_turn_instance_id,
      accepted_closeout: lifecycleCloseout,
    };
  }

  const recovery: JsonObject = {
    schema_version: UNSETTLED_HOST_TURN_RECOVERY_SCHEMA_VERSION,
    state: "recovery_required",
    reason_code: "required_closeout_receipt_missing",
    prior_turn_instance_id: selected.prior_turn_instance_id,
    prior_event_id: selected.event_id,
    binding_kind: selected.binding_kind,
    binding_id: selected.binding_id,
    settlement_effect_id: selected.settlement_effect_id,
    missing_receipts: missingReceipts,
    accepted_closeouts: [...ACCEPTED_CLOSEOUTS],
    external_state_policy: "typed_host_observation_only",
    quota_policy: "no_spend_for_recovery_transition",
  };
  if (todo !== null) {
    recovery.binding_task_class = todo.task_class;
    recovery.binding_target_key = todo.target_key;
    recovery.binding_cadence = todo.cadence;
  }
  const admissions = jsonObject(request.recovery_admissions);
  const executionLoss = jsonObject(admissions?.execution_loss);
  const canReportExecutionLoss = executionLoss !== null && selected.binding_kind === "todo"
    && todo?.task_class === "advancement_task" && todo.status === "open" && missingReceipts.length === 2;
  const repair = canReportExecutionLoss ? "execution_loss_closeout"
    : replanSpendOwed ? "resume_prior_turn" : recoveryRepair(selected.binding_kind, todo);
  if (canReportExecutionLoss) recovery.execution_loss = executionLoss;
  // The typed repair lane lets the CLI renderer project its command list
  // without re-deriving which closeout family the Turn belongs to.
  recovery.repair = repair;
  const count = admissions?.count ?? 0;
  if (typeof count !== "number" || !Number.isSafeInteger(count) || count < 0) {
    throw new EffectRuntimeRequestError("recovery admission count must be a nonnegative integer");
  }
  const checkpoint = admissionCheckpoint(selected, missingReceipts,
    optionalHeartbeatString(admissions?.owner_action_id));
  recovery.admission_checkpoint = checkpoint;
  recovery.admissions_without_progress = count;
  recovery.admission_limit = RECOVERY_ADMISSION_LIMIT;
  const writerRequired = canReportExecutionLoss && executionLoss.current_control_writer_active !== true;
  const attention = count >= RECOVERY_ADMISSION_LIMIT || writerRequired;
  if (!attention && !canReportExecutionLoss && selected.resume_turn_instance_id !== undefined) {
    recovery.resume_turn_instance_id = selected.resume_turn_instance_id;
  }
  const attentionReason = writerRequired ? "execution_loss_control_writer_required"
    : "unsettled_recovery_admission_limit";
  const obligation = recoveryObligation(repair, selected.binding_id);
  if (attention) {
    recovery.state = "attention_required";
    recovery.reason_code = attentionReason;
    Object.assign(obligation, {
      must_attempt_work: false,
      notify: "NOTIFY",
      reason_code: attentionReason,
      reason: "prior host Turn recovery exhausted its unchanged admission allowance",
      recommendation_reason: "recovery needs receipt progress or explicit owner resume",
      unsettled_reason: "unchanged prior host Turn recovery requires attention",
      recommended_action: "Repair the named original Turn's missing receipts, or explicitly stop and resume the Goal as owner to renew the recovery allowance; do not create a new debt or invent a closeout",
    });
  }
  if (canReportExecutionLoss) {
    obligation.reason = "the original execution lease generation is fenced";
    obligation.recommendation_reason = "execution-loss closeout requires current control-writer proof";
    obligation.unsettled_reason = "the fenced original Turn needs an administrative closeout";
    if (writerRequired) obligation.reason = "the original execution lease is fenced and the current control-writer proof is unavailable";
    obligation.recommended_action = executionLoss.current_control_writer_active === true
      ? "Use the original Turn and current control-writer proof for execution-loss closeout without debit. Verify the closeout before fresh work."
      : "The original execution lease is no longer available. Obtain authorized control-writer proof for the same Todo before execution-loss closeout. The replacement cannot resume the original business execution.";
  }
  return {
    schema_version: UNSETTLED_HOST_TURN_RECOVERY_RESULT_SCHEMA,
    status: attention ? "attention_required" : "recovery_required",
    prior_turn_instance_id: selected.prior_turn_instance_id,
    recovery,
    obligation,
  };
}
