import { isAbsolute, join } from "node:path";
import {isDeepStrictEqual} from "node:util";
import {BARE_SHA256_PATTERN, ENVELOPED_SHA256_PATTERN} from "../content_digest.ts";
import {canonicalAuthoritySha256} from "../coordination/authority_store_codec.ts";
import {EXECUTION_LOSS_CLOSEOUT_SCHEMA, isExecutionLossCloseout} from "./execution_loss_closeout_record.ts";
import {SIDE_EFFECT_FREE_TURN_ARCHIVAL_SCHEMA, isSideEffectFreeTurnArchival} from "./side_effect_free_turn_archival_record.ts";

import {
  isDeeplyFrozenReceiptLogRecords,
  readReceiptLogSnapshot,
} from "../runtime/receipt_log_snapshot.ts";
import {
  committedGoalRolloutEvents,
  heartbeatReceiptsFromEvents,
  readGoalRolloutEventSnapshot,
  strictGoalRolloutEvents,
  type GoalRolloutEventSnapshot,
} from "../rollout_receipt_log.ts";
import {
  effectIdsMatch,
  settlementBindReduce,
  settlementFailed,
  executionRequestSubject, settlementIdentity,
  settlementIdentityPayload,
  settlementPure,
  settlementReceipt,
  settlementResultPayload,
  type JsonObject,
  type SettlementIdentity,
  type SettlementResult,
} from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import { hasMonitorPollTransaction } from "./monitor_poll_commit.ts";
import {
  readQuotaSpendEventFromRun,
  verifyCommittedQuotaAccountingArtifactTransaction,
} from "./accounting_artifact_transaction.ts";
import {
  jsonObject,
  requireJsonObject,
  requireNonEmptyString,
} from "../runtime_decode.ts";
import {
  normalizeDeliveryWorkspaceCausality,
  type DeliveryWorkspaceCausality,
} from "./settlement_workspace_causality.ts";
import {
  isBoundedBlockedRetry,
  isAcceptedBlockedReplanWriteback,
  isUnqualifiedBlockedReplanWriteback,
  qualifySettlementHistory,
  isCommittedMonitorPollEffect,
  isAcceptedProgressWriteback,
  isAcceptedReplanWriteback,
  isCapabilityRetirementWriteback,
  needsCheckpointSupplement,
  receiptBoundMonitorPhase,
  receiptBoundReplayPhase,
  type ReceiptBoundReplayPhase,
} from "./settlement_phase.ts";
import { isTurnScopedSettlementOutcome } from "../work_items/delivery_outcome.ts";
import {
  decodeRefreshRetry,
  isMaterialMonitorPoll,
  refreshRecovery,
  type RefreshRetryRequest,
} from "./refresh_recovery.ts";
import {
  admitsAutonomousReplan,
  heartbeatReceiptDetails as details,
  heartbeatReceiptFactFromEvent,
  normalizeHeartbeatReplanObligationId as normalizeReplanObligationId,
  normalizeHeartbeatTodoId as normalizeTodoId,
  normalizeHeartbeatWorkLaneObligationId as normalizeWorkLaneObligationId,
  optionalHeartbeatString as optionalString,
  selectAdmissionHeartbeatReceipt,
  selectEffectiveHeartbeatReceipt,
  heartbeatWorkRequalification,
  validateHeartbeatTakeoverParent,
  heartbeatPreparedLease,
  heartbeatPreparedWorkAdmission,
  isHeartbeatLeaseReadiness,
  type HeartbeatReceiptFact,
} from "./heartbeat_receipt_identity.ts";

import {
  candidateReadbackBinding,
  assessCloseoutReceipts,
  selectCloseoutCandidates,
  type PriorHostTurnCloseoutCandidate,
} from "./prior_turn_closeout.ts";
import { refreshExternalDelivery } from "./refresh_external_delivery.ts";
import { BLOCKED_WAIT_REQUEST_SCHEMA, prepareBlockedWait, RECEIPT_BOUND_WAIT_REQUEST_SCHEMA, projectReceiptBoundWait, isMonitorUnavailableWait } from "./blocked_wait.ts";
import {nativeChildReportAdmission} from "../capabilities/native_child_admission.ts";
import {EffectiveAction} from "./effective_action.generated.ts";
import {
  projectSemanticReplanGuard,
  SEMANTIC_REPLAN_GUARD_SCHEMA,
} from "./semantic_replan_guard.ts";

export { projectSemanticReplanGuard, SEMANTIC_REPLAN_GUARD_SCHEMA };
import {
  parseQuotaAccountingOwner,
  quotaGoalRef,
  quotaOwnerOwnsProjection,
  withBorrowedQuotaAccountingOwner,
  withQuotaAccountingOwner,
  type QuotaAccountingOwner,
  type QuotaProjectionScope,
} from "./source_admission.ts";

export const QUOTA_SETTLEMENT_READBACK_REQUEST_SCHEMA =
  "loopx_quota_settlement_readback_request_v0";
export const QUOTA_SETTLEMENT_READBACK_RESULT_SCHEMA =
  "loopx_quota_settlement_readback_result_v0";
export const QUOTA_SETTLEMENT_BATCH_STATUS_REQUEST_SCHEMA =
  "loopx_quota_settlement_batch_status_request_v0";
export const QUOTA_SETTLEMENT_BATCH_STATUS_RESULT_SCHEMA =
  "loopx_quota_settlement_batch_status_result_v0";
const MAX_SETTLEMENT_BATCH_STATUS_ITEMS = 512;

// Where the guard compiles the repair for an owed prior Turn. The repair lane
// depends on the bound Todo's facts, which this read model does not read, so
// the refusal names that compiled contract instead of guessing a command.
const PRIOR_TURN_RECOVERY_ACTIONS_REF = "interaction_contract.cli_channel.next_cli_actions";

interface OwedPriorTurn extends PriorHostTurnCloseoutCandidate {
  missing_receipts: string[];
}

type OwedPriorTurnLookup = (agentId: string, turnInstanceId: string) => OwedPriorTurn | null;

const TURN_INSTANCE_ID_PATTERN = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/;
const AGENT_ID_PATTERN = /^[a-z][a-z0-9_.:@-]{0,79}$/;

interface ReadbackRequest {
  runtime_root: string;
  goal_id: string;
  agent_id: string | null;
  todo_id: string | null;
  turn_instance_id: string | null;
  replan_obligation_id: string | null;
  infer_turn_instance_id: boolean;
  allow_unbound_binding: boolean;
  resolve_original_binding: boolean;
  pending_closeout: boolean;
  borrow_source_admission: boolean;
  include_record_bodies: boolean;
  tolerate_malformed_history: boolean;
  refresh_retry: RefreshRetryRequest | null;
  heartbeat_reentry_guard: JsonObject | null;
  inbox_observed_directory_sha256?: string | null;
  owner: QuotaProjectionScope;
}

export interface QuotaSettlementReadbackSnapshot {
  readonly runtimeRoot: string;
  readonly goalId: string;
  readonly events: readonly JsonObject[];
  readonly runs: readonly JsonObject[];
  readonly eventsByTurn: ReadonlyMap<string, readonly JsonObject[]>;
  readonly runsByTurn: ReadonlyMap<string, readonly JsonObject[]>;
  readonly runsByEffectRef: ReadonlyMap<string, readonly JsonObject[]>;
  readonly runPositions: ReadonlyMap<JsonObject, number>;
}

interface ResultBundle extends JsonObject {
  result: SettlementResult;
  payload: JsonObject;
}

interface MatchedSpendRecords {
  run: JsonObject | null;
  receipt: JsonObject | null;
  admissionSource?: unknown;
}

interface SpendTerms {
  slots: unknown;
  source: unknown;
}

const ORIGINAL_TURN_SPEND_SLOTS = 1;

type SettlementProgressState = "identity_required" | "writeback_required" |
  "writeback_receipt_required" | "spend_required" | "spend_receipt_required" | "settled";

function settlementScope(
  runtimeRootValue: unknown,
  goalIdValue: unknown,
): { runtimeRoot: string; goalId: string } {
  const runtimeRoot = requireNonEmptyString(runtimeRootValue, "runtime_root");
  if (!isAbsolute(runtimeRoot)) {
    throw new EffectRuntimeRequestError("runtime_root must be absolute");
  }
  const goalId = requireNonEmptyString(goalIdValue, "goal_id");
  if (goalId === "." || goalId === ".." || goalId.includes("/") || goalId.includes("\\")) {
    throw new EffectRuntimeRequestError("goal_id must be a single path segment");
  }
  return {runtimeRoot, goalId};
}

/** Validate the canonical scope before callers perform optional receipt IO. */
export function validateQuotaSettlementScope(
  runtimeRootValue: unknown,
  goalIdValue: unknown,
): { runtimeRoot: string; goalId: string } {
  return settlementScope(runtimeRootValue, goalIdValue);
}

/** Receipt verification owns progress; a durable debit alone is not settlement. */
function settlementProgress(
  identity: SettlementResult, writeback: SettlementResult, spend: SettlementResult,
  writebackRun: JsonObject | null, spendRun: JsonObject | null,
  spendSource: unknown = "heartbeat",
  noSpendKind: "typed_blocked_writeback_no_spend" | "capability_duty_retired_no_spend" | null = null,
): JsonObject {
  const source = spendSource ?? "heartbeat";
  if (source !== "heartbeat" && source !== "visible-goal") {
    throw new EffectRuntimeRequestError("settlement spend source is invalid", "malformed_settlement_state");
  }
  const state: SettlementProgressState = identity.failure ? "identity_required"
    : writeback.failure ? (writebackRun ? "writeback_receipt_required" : "writeback_required")
    : noSpendKind ? "settled"
    : spend.failure ? (spendRun ? "spend_receipt_required" : "spend_required")
    : "settled";
  return {
    schema_version: "quota_settlement_progress_v0", state,
    next_step: identity.failure ? "validation" : writeback.failure ? "durable_writeback"
      : noSpendKind ? null : spend.failure ? "quota_spend" : null,
    quota_spend_source: source,
    ...(noSpendKind ? {
      closeout_kind: noSpendKind,
    } : {}),
  };
}

function optionalRequestString(value: unknown, label: string): string | null {
  if (value === null || value === undefined) return null;
  if (typeof value !== "string") {
    throw new EffectRuntimeRequestError(`${label} must be a string or null`);
  }
  return value.trim() || null;
}

function normalizeAgentId(value: unknown): string | null {
  const candidate = String(value ?? "").trim().toLowerCase().replace(/\s+/g, "-");
  return candidate && AGENT_ID_PATTERN.test(candidate) ? candidate : null;
}

function decodeRequest(
  value: unknown,
  admittedOwner?: QuotaAccountingOwner,
): ReadbackRequest & {owner: QuotaAccountingOwner} {
  const request = requireJsonObject(value, "quota settlement readback request");
  if (request.schema_version !== QUOTA_SETTLEMENT_READBACK_REQUEST_SCHEMA) {
    throw new EffectRuntimeRequestError(
      "Quota settlement readback request schema mismatch",
    );
  }
  const {runtimeRoot, goalId} = settlementScope(
    request.runtime_root,
    request.goal_id,
  );
  if (typeof request.infer_turn_instance_id !== "boolean") {
    throw new EffectRuntimeRequestError("infer_turn_instance_id must be a boolean");
  }
  if (typeof request.allow_unbound_binding !== "boolean") {
    throw new EffectRuntimeRequestError("allow_unbound_binding must be a boolean");
  }
  if (request.resolve_original_binding !== undefined &&
      typeof request.resolve_original_binding !== "boolean") {
    throw new EffectRuntimeRequestError("resolve_original_binding must be a boolean");
  }
  if (request.include_record_bodies !== undefined && typeof request.include_record_bodies !== "boolean") {
    throw new EffectRuntimeRequestError("include_record_bodies must be a boolean");
  }
  const inboxDirectory = optionalRequestString(request.inbox_observed_directory_sha256, "inbox_observed_directory_sha256");
  if (inboxDirectory !== null && !BARE_SHA256_PATTERN.test(inboxDirectory)) {
    throw new EffectRuntimeRequestError("inbox_observed_directory_sha256 must be a SHA-256 digest");
  }
  if (
    request.tolerate_malformed_history !== undefined &&
    typeof request.tolerate_malformed_history !== "boolean"
  ) {
    throw new EffectRuntimeRequestError(
      "tolerate_malformed_history must be a boolean",
    );
  }
  if (request.resolve_original_binding === true && request.infer_turn_instance_id) {
    throw new EffectRuntimeRequestError("original binding requires an explicit Turn identity");
  }
  if (request.pending_closeout !== undefined && typeof request.pending_closeout !== "boolean") {
    throw new EffectRuntimeRequestError("pending_closeout must be a boolean");
  }
  if (request.pending_closeout === true && (request.infer_turn_instance_id || request.allow_unbound_binding
      || request.refresh_retry != null || request.heartbeat_reentry_guard != null || request.spend_precheck === true)) {
    throw new EffectRuntimeRequestError("pending closeout is a read-only receipt recovery, not inference or settlement admission");
  }
  if (
    request.borrow_source_admission !== undefined
    && typeof request.borrow_source_admission !== "boolean"
  ) {
    throw new EffectRuntimeRequestError(
      "borrow_source_admission must be a boolean",
    );
  }
  if (
    admittedOwner !== undefined
    && (request.goal_ref !== undefined || request.source_admission !== undefined)
  ) {
    throw new EffectRuntimeRequestError(
      "admitted settlement readback must use its parsed quota owner",
      "quota_source_admission_invalid",
    );
  }
  if (
    admittedOwner?.kind === "exact_source"
    && admittedOwner.goalRef.goalId.value !== goalId
  ) {
    throw new EffectRuntimeRequestError(
      "admitted quota owner does not match settlement goal_id",
      "quota_source_admission_invalid",
    );
  }
  const owner = admittedOwner ?? parseQuotaAccountingOwner({
    goalRefValue: request.goal_ref,
    sourceAdmissionValue: request.source_admission,
    runtimeRoot,
    goalId,
  });
  if (request.borrow_source_admission === true && owner.kind !== "exact_source") {
    throw new EffectRuntimeRequestError(
      "borrow_source_admission requires exact source admission",
      "quota_source_admission_invalid",
    );
  }
  return {
    runtime_root: runtimeRoot,
    goal_id: goalId,
    agent_id: optionalRequestString(request.agent_id, "agent_id"),
    todo_id: optionalRequestString(request.todo_id, "todo_id"),
    turn_instance_id: optionalRequestString(
      request.turn_instance_id,
      "turn_instance_id",
    ),
    replan_obligation_id: optionalRequestString(
      request.replan_obligation_id,
      "replan_obligation_id",
    ),
    infer_turn_instance_id: request.infer_turn_instance_id,
    allow_unbound_binding: request.allow_unbound_binding,
    resolve_original_binding: request.resolve_original_binding === true,
    pending_closeout: request.pending_closeout === true,
    borrow_source_admission: request.borrow_source_admission === true,
    include_record_bodies: request.include_record_bodies !== false,
    tolerate_malformed_history: request.tolerate_malformed_history === true,
    refresh_retry: decodeRefreshRetry(request.refresh_retry),
    heartbeat_reentry_guard: request.heartbeat_reentry_guard == null ? null
      : requireJsonObject(request.heartbeat_reentry_guard, "heartbeat_reentry_guard"),
    inbox_observed_directory_sha256: inboxDirectory,
    owner,
  };
}

async function readRunReceipts(
  path: string,
  tolerateMalformedHistory: boolean = false,
): Promise<readonly JsonObject[]> {
  const snapshot = await readReceiptLogSnapshot(path);
  if (!tolerateMalformedHistory && snapshot?.firstErrorLine != null) {
    throw new EffectRuntimeRequestError(
      `settlement readback line ${snapshot.firstErrorLine} is malformed`,
      "malformed_settlement_state",
    );
  }
  return snapshot?.records ?? [];
}

function turnKey(
  goalId: string | null,
  agentId: string | null,
  turnInstanceId: string | null,
): string | null {
  return goalId && agentId && turnInstanceId
    ? `${goalId}\u0000${agentId}\u0000${turnInstanceId}`
    : null;
}

function appendIndexed(
  index: Map<string, JsonObject[]>,
  key: string | null,
  record: JsonObject,
): void {
  if (key === null) return;
  const existing = index.get(key);
  if (existing) existing.push(record);
  else index.set(key, [record]);
}

interface CachedRunsIndex {
  readonly runsByTurn: ReadonlyMap<string, readonly JsonObject[]>;
  readonly runsByEffectRef: ReadonlyMap<string, readonly JsonObject[]>;
  readonly runPositions: ReadonlyMap<JsonObject, number>;
}

const eventsByTurnCache = new WeakMap<
  readonly JsonObject[],
  ReadonlyMap<string, readonly JsonObject[]>
>();
const runsIndexCache = new WeakMap<
  readonly JsonObject[],
  CachedRunsIndex
>();

function freezeIndexedBuckets(index: Map<string, JsonObject[]>): void {
  for (const bucket of index.values()) Object.freeze(bucket);
}

function indexEventsByTurn(events: readonly JsonObject[]): ReadonlyMap<string, readonly JsonObject[]> {
  const cacheable = isDeeplyFrozenReceiptLogRecords(events);
  if (cacheable) {
    const cached = eventsByTurnCache.get(events);
    if (cached !== undefined) return cached;
  }
  const eventsByTurn = new Map<string, JsonObject[]>();
  for (const event of events) {
    appendIndexed(
      eventsByTurn,
      turnKey(
        optionalString(event.goal_id),
        optionalString(event.agent_id),
        optionalString(event.run_id),
      ),
      event,
    );
  }
  if (cacheable) {
    freezeIndexedBuckets(eventsByTurn);
    eventsByTurnCache.set(events, eventsByTurn);
  }
  return eventsByTurn;
}

function indexRunsRecords(runs: readonly JsonObject[]): CachedRunsIndex {
  const cacheable = isDeeplyFrozenReceiptLogRecords(runs);
  if (cacheable) {
    const cached = runsIndexCache.get(runs);
    if (cached !== undefined) return cached;
  }
  const runsByTurn = new Map<string, JsonObject[]>();
  const runsByEffectRef = new Map<string, JsonObject[]>();
  const runPositions = new Map<JsonObject, number>();
  for (const [position, run] of runs.entries()) {
    runPositions.set(run, position);
    appendIndexed(
      runsByTurn,
      turnKey(
        optionalString(run.goal_id),
        normalizeAgentId(run.agent_id),
        optionalString(run.turn_instance_id),
      ),
      run,
    );
    const ref = optionalString(run.effect_ref);
    appendIndexed(runsByEffectRef, ref, run);
    const effect = optionalString(jsonObject(run.settlement_identity)?.effect_id);
    const step = run.classification === "quota_slot_spent" ? "quota_spend" : "durable_writeback";
    const nestedRef = effect ? `${effect}#${step}` : null;
    if (nestedRef !== ref) appendIndexed(runsByEffectRef, nestedRef, run);
    if (step === "quota_spend") {
      const debitRef = optionalString(jsonObject(run.quota_spend_commit)?.effect_id);
      if (debitRef !== ref && debitRef !== nestedRef) appendIndexed(runsByEffectRef, debitRef, run);
    }
  }
  const result: CachedRunsIndex = { runsByTurn, runsByEffectRef, runPositions };
  if (cacheable) {
    freezeIndexedBuckets(runsByTurn);
    freezeIndexedBuckets(runsByEffectRef);
    runsIndexCache.set(runs, result);
  }
  return result;
}

function indexSettlementSnapshot(
  runtimeRoot: string,
  goalId: string,
  events: readonly JsonObject[],
  runs: readonly JsonObject[],
): QuotaSettlementReadbackSnapshot {
  const eventsByTurn = indexEventsByTurn(events);
  const { runsByTurn, runsByEffectRef, runPositions } = indexRunsRecords(runs);
  return {
    runtimeRoot,
    goalId,
    events,
    runs,
    eventsByTurn,
    runsByTurn,
    runsByEffectRef,
    runPositions,
  };
}

/** Load one immutable settlement snapshot for one or many readbacks. */
export async function readQuotaSettlementSnapshot(
  runtimeRoot: string,
  goalId: string,
  rolloutSnapshot?: GoalRolloutEventSnapshot | null,
  tolerateMalformedHistory: boolean = false,
): Promise<QuotaSettlementReadbackSnapshot> {
  settlementScope(runtimeRoot, goalId);
  if (
    rolloutSnapshot !== undefined &&
    rolloutSnapshot !== null &&
    (
      rolloutSnapshot.runtimeRoot !== runtimeRoot ||
      rolloutSnapshot.goalId !== goalId
    )
  ) {
    throw new EffectRuntimeRequestError(
      "rollout event snapshot does not match the settlement scope",
      "settlement_snapshot_scope_mismatch",
    );
  }
  const goalRoot = join(runtimeRoot, "goals", goalId);
  const [snapshot, runs] = await Promise.all([
    rolloutSnapshot === undefined
      ? readGoalRolloutEventSnapshot(runtimeRoot, goalId)
      : Promise.resolve(rolloutSnapshot),
    readRunReceipts(join(goalRoot, "runs", "index.jsonl"), tolerateMalformedHistory),
  ]);
  // Settlement-authority callers keep failing closed on the first damaged row.
  // The scheduler follow-up route only needs the receipts it can actually read,
  // so it opts into the same tolerant view the heartbeat reader already uses.
  // Both views still ignore an unterminated row: the append owner will drop it
  // before writing the next record.
  return indexSettlementSnapshot(
    runtimeRoot,
    goalId,
    tolerateMalformedHistory
      ? committedGoalRolloutEvents(snapshot)
      : strictGoalRolloutEvents(snapshot),
    runs,
  );
}

export function indexedEvents(
  snapshot: QuotaSettlementReadbackSnapshot,
  goalId: string,
  agentId: string,
  turnInstanceId: string,
): readonly JsonObject[] {
  return snapshot.eventsByTurn.get(
    turnKey(goalId, agentId, turnInstanceId)!,
  ) ?? [];
}

function indexedRuns(
  snapshot: QuotaSettlementReadbackSnapshot,
  identity: SettlementIdentity,
): readonly JsonObject[] {
  return snapshot.runsByTurn.get(
    turnKey(identity.goal_id, identity.agent_id, identity.turn_instance_id)!,
  ) ?? [];
}

/** One committed-poll rule for settlement and prior-Turn closeout. */
export function committedMonitorPollFromSnapshot(
  snapshot: QuotaSettlementReadbackSnapshot,
  identity: Pick<SettlementIdentity, "goal_id" | "agent_id" | "turn_instance_id" | "todo_id">,
  owner: QuotaProjectionScope = {kind: "alias"},
): JsonObject | null {
  if (snapshot.goalId !== identity.goal_id) {
    throw new EffectRuntimeRequestError("monitor poll snapshot scope mismatch");
  }
  const runs = snapshot.runsByTurn.get(
    turnKey(identity.goal_id, identity.agent_id, identity.turn_instance_id)!,
  ) ?? [];
  return [...runs].reverse().find((run) =>
    quotaOwnerOwnsProjection(owner, run.goal_ref) &&
    run.classification === "quota_monitor_poll" &&
    optionalString(run.goal_id) === identity.goal_id &&
    optionalString(run.agent_id) === identity.agent_id &&
    optionalString(run.turn_instance_id) === identity.turn_instance_id &&
    normalizeTodoId(run.todo_id) === identity.todo_id &&
    isCommittedMonitorPollEffect(jsonObject(run.quota_monitor_poll_commit)?.effect_id, identity)
  ) ?? null;
}

function spendCandidateRuns(
  snapshot: QuotaSettlementReadbackSnapshot,
  identity: SettlementIdentity,
  turnRuns: readonly JsonObject[],
): readonly JsonObject[] {
  const effectRuns = snapshot.runsByEffectRef.get(
    `${identity.effect_id}#quota_spend`,
  ) ?? [];
  if (effectRuns.length === 0) return turnRuns;
  return [...new Set([...turnRuns, ...effectRuns])].sort(
    (left, right) =>
      (snapshot.runPositions.get(left) ?? -1) -
      (snapshot.runPositions.get(right) ?? -1),
  );
}

function contradictsBinding(record: JsonObject | null, identity: SettlementIdentity): boolean {
  if (!record) return false;
  if (record.request_subject != null && !isDeepStrictEqual(record.request_subject, identity.request_subject)) return true;
  const fields = ["goal_id", "agent_id", "turn_instance_id", "todo_id", "replan_obligation_id", "work_lane_obligation_id", "binding_kind", "binding_id"] as const;
  for (const field of fields) {
    const raw = record[field];
    if (raw == null) continue;
    if (typeof raw !== "string") return true;
    const value = raw.trim();
    if (!value) continue;
    if (field === "agent_id") {
      if (normalizeAgentId(value) !== identity.agent_id) return true;
    } else if (field === "todo_id") {
      if (value.toLowerCase() !== identity.todo_id) return true;
    } else if (value !== identity[field]) return true;
  }
  return false;
}

/** A legacy row can omit its binding, but a claimed effect cannot name two different Turns. */
function conflictingRunBinding(snapshot: QuotaSettlementReadbackSnapshot, identity: SettlementIdentity,
  owner: QuotaProjectionScope, turnRuns: readonly JsonObject[]): boolean {
  const writebacks = new Set(snapshot.runsByEffectRef.get(`${identity.effect_id}#durable_writeback`) ?? []);
  const candidates = new Set(turnRuns.filter(run => runMatchesBinding(run, identity)));
  for (const step of ["durable_writeback", "quota_spend"]) {
    for (const run of snapshot.runsByEffectRef.get(`${identity.effect_id}#${step}`) ?? []) candidates.add(run);
  }
  for (const run of candidates) {
    if (!quotaOwnerOwnsProjection(owner, run.goal_ref)) continue;
    const spend = run.classification === "quota_slot_spent";
    if (!spend && !isTurnScopedSettlementOutcome(run.delivery_outcome, run.progress_observation, identity.binding_id)) {
      const observedWorkItem = optionalString(jsonObject(run.progress_observation)?.work_item_id);
      if (writebacks.has(run) && isTurnScopedSettlementOutcome(
        run.delivery_outcome, run.progress_observation, observedWorkItem,
      )) return true;
      continue;
    }
    if (!runEffectMatches(run, identity, spend ? "quota_spend" : "durable_writeback")) return true;
    if (contradictsBinding(run, identity) || contradictsBinding(jsonObject(run.settlement_identity), identity)) return true;
  }
  return false;
}

function persistedIdentityMatches(
  rawIdentity: unknown,
  expectedEffectId: string,
): boolean {
  if (rawIdentity === undefined) return true;
  const identity = jsonObject(rawIdentity);
  if (!identity) return false;
  return optionalString(identity.effect_id) === expectedEffectId;
}

function quotaSpendMetadataMatches(
  rawMetadata: unknown,
  effectRef: string | null,
  expectedEffectRef: string,
): boolean {
  if (rawMetadata === undefined) return true;
  const metadata = jsonObject(rawMetadata);
  const metadataEffectId = optionalString(metadata?.effect_id);
  return metadataEffectId === expectedEffectRef &&
    (effectRef === null || metadataEffectId === effectRef);
}

function runEffectMatches(
  run: JsonObject,
  identity: SettlementIdentity,
  stepKind: "durable_writeback" | "quota_spend",
): boolean {
  const expectedEffectId = identity.effect_id;
  const expectedEffectRef = `${expectedEffectId}#${stepKind}`;
  const effectRef = optionalString(run.effect_ref);
  return persistedIdentityMatches(run.settlement_identity, expectedEffectId) &&
    (!effectRef || effectRef === expectedEffectRef) &&
    (stepKind !== "quota_spend" ||
      quotaSpendMetadataMatches(run.quota_spend_commit, effectRef, expectedEffectRef));
}

/** Upgrade a legacy bound review receipt without changing its Turn identity.
 *
 * Older receipts retained the selected replan obligation but not the review
 * source that proves a regenerated frontier still represents the same duty.
 * The correction is append-only: the caller serializes the returned details
 * under the receipt-log lock.  It is admitted only while closeout has not
 * started and both the old and current guards select this exact binding.
 */
function requalifyHeartbeatReceipt(
  heartbeatReceipt: JsonObject,
  currentDetails: JsonObject,
  identity: SettlementIdentity,
  replayPhase: ReceiptBoundReplayPhase,
  closeoutStarted: boolean,
  completedTurnEvent: JsonObject | null = null,
): JsonObject {
  const work = heartbeatWorkRequalification(
    heartbeatReceipt,
    currentDetails,
    identity,
    replayPhase,
    closeoutStarted,
    completedTurnEvent,
  );
  if (work.append === true || replayPhase !== "open" || closeoutStarted ||
      identity.binding_kind !== "autonomous_replan") return work;

  const originalDetails = details(heartbeatReceipt);
  const originalGuard = projectSemanticReplanGuard(originalDetails);
  const currentGuard = projectSemanticReplanGuard(currentDetails);
  if (originalGuard.selected_obligation_id !== identity.replan_obligation_id ||
      currentGuard.selected_obligation_id !== identity.replan_obligation_id ||
      originalGuard.selected_review_source != null ||
      currentGuard.selected_review_source == null) return work;

  const upgraded = {...originalDetails};
  for (const field of ["semantic_replan_review_kind", "semantic_replan_review_stop_condition",
    "semantic_replan_review_stop_condition_sha256", "semantic_replan_review_stop_contract_id",
    "semantic_replan_review_frontier_revision", "semantic_replan_review_trigger_checkpoints"]) {
    if (currentDetails[field] !== undefined) upgraded[field] = currentDetails[field]!;
  }
  upgraded.settlement_receipt_revision = "review_guard_upgrade";
  return {append: true, details: upgraded};
}

function runMatchesBinding(run: JsonObject, identity: SettlementIdentity): boolean {
  return normalizeTodoId(run.todo_id) === identity.todo_id &&
    normalizeReplanObligationId(run.replan_obligation_id) ===
      identity.replan_obligation_id &&
    normalizeWorkLaneObligationId(run.work_lane_obligation_id) ===
      (identity.work_lane_obligation_id ?? null);
}

function findWriteback(
  runs: readonly JsonObject[],
  identity: SettlementIdentity,
): JsonObject | null {
  return [...runs].reverse().find((run) =>
    optionalString(run.goal_id) === identity.goal_id &&
    optionalString(run.turn_instance_id) === identity.turn_instance_id &&
    runMatchesBinding(run, identity) &&
    normalizeAgentId(run.agent_id) === identity.agent_id &&
    runEffectMatches(run, identity, "durable_writeback") &&
    isTurnScopedSettlementOutcome(
      run.delivery_outcome,
      run.progress_observation,
      identity.todo_id ?? identity.replan_obligation_id ?? identity.work_lane_obligation_id ?? (identity.request_subject ? identity.binding_id : null),
    )
  ) ?? null;
}

function findSpend(
  runs: readonly JsonObject[],
  identity: SettlementIdentity,
): JsonObject | null {
  return [...runs].reverse().find((run) =>
    run.classification === "quota_slot_spent" &&
    optionalString(run.goal_id) === identity.goal_id &&
    normalizeAgentId(run.agent_id) === identity.agent_id &&
    (
      (optionalString(run.turn_instance_id) === identity.turn_instance_id &&
        runMatchesBinding(run, identity) &&
        runEffectMatches(run, identity, "quota_spend")) ||
      // Older quota commit rows predate persisted turn bindings. Their
      // exact effect ref is the durable identity for this replay path.
      optionalString(run.effect_ref) === `${identity.effect_id}#quota_spend` &&
        runEffectMatches(run, identity, "quota_spend")
    )
  ) ?? null;
}

function findStepEvent(
  events: readonly JsonObject[],
  identity: SettlementIdentity,
  eventKind: string,
): JsonObject | null {
  return [...events].reverse().find((event) =>
    event.event_kind === eventKind &&
    optionalString(event.goal_id) === identity.goal_id &&
    optionalString(event.agent_id) === identity.agent_id &&
    optionalString(event.run_id) === identity.turn_instance_id &&
    optionalString(details(event).settlement_effect_id) === identity.effect_id
  ) ?? null;
}

/**
 * Resolve the Turn's effective receipt, or null when it persisted no guard.
 *
 * The identity rule lives in one module, so the readback resolves the effective
 * receipt through the same reduction the closeout selector uses.
 */
function effectiveHeartbeatReceipt(
  events: readonly JsonObject[],
  identity: Pick<SettlementIdentity, "goal_id" | "agent_id" | "turn_instance_id">,
): JsonObject | null {
  const entries: { fact: HeartbeatReceiptFact; value: JsonObject }[] = [];
  for (const event of events) {
    if (event.event_kind !== "quota_should_run") continue;
    if (optionalString(event.goal_id) !== identity.goal_id) continue;
    if (optionalString(event.agent_id) !== identity.agent_id) continue;
    if (optionalString(event.run_id) !== identity.turn_instance_id) continue;
    entries.push({ fact: heartbeatReceiptFactFromEvent(event), value: event });
  }
  return entries.length === 0
    ? null
    : selectEffectiveHeartbeatReceipt(identity.goal_id, identity.agent_id, entries);
}

/** First bound receipt in the same already filtered Turn list. */
function admissionHeartbeatReceipt(
  events: readonly JsonObject[],
  identity: Pick<SettlementIdentity, "goal_id" | "agent_id" | "turn_instance_id">,
): JsonObject | null {
  const entries: { fact: HeartbeatReceiptFact; value: JsonObject }[] = [];
  for (const event of events) {
    if (event.event_kind !== "quota_should_run") continue;
    if (optionalString(event.goal_id) !== identity.goal_id) continue;
    if (optionalString(event.agent_id) !== identity.agent_id) continue;
    if (optionalString(event.run_id) !== identity.turn_instance_id) continue;
    entries.push({ fact: heartbeatReceiptFactFromEvent(event), value: event });
  }
  return entries.length === 0
    ? null
    : selectAdmissionHeartbeatReceipt(identity.goal_id, identity.agent_id, entries);
}

type AdmittedClaimLeaseEpoch = {
  claimLeaseEpoch: number | null;
  legacyClaimOnlyAdmission: boolean;
};

function admittedClaimLeaseEpoch(receipt: JsonObject | null, todoId: string | null): AdmittedClaimLeaseEpoch {
  const facts = details(receipt);
  if (todoId === null || normalizeTodoId(facts.selected_todo_id) !== todoId ||
      facts.prepared_lease_required !== true || facts.ok !== true || facts.should_run !== true ||
      facts.must_attempt_work !== true || facts.quiet_noop_allowed !== false ||
      facts.delivery_allowed !== false || facts.closeout_required !== false) {
    return {claimLeaseEpoch: null, legacyClaimOnlyAdmission: false};
  }

  const epoch = facts.claim_lease_epoch;
  if (epoch === undefined) {
    // Older claim-only receipts did not record claim_lease_epoch; surface a
    // dedicated legacy flag instead of assuming generation 1.
    return {
      claimLeaseEpoch: null,
      legacyClaimOnlyAdmission: receipt?.status === EffectiveAction.NORMAL_RUN &&
        facts.quota_command === "should-run" && facts.interaction_mode === "skip",
    };
  }
  if (typeof epoch !== "number" || !Number.isSafeInteger(epoch) || epoch < 1) {
    throw new EffectRuntimeRequestError("Task claim admission has a malformed lease epoch", "malformed_settlement_state");
  }
  return {claimLeaseEpoch: epoch, legacyClaimOnlyAdmission: false};
}

function heartbeatValidationEvent(
  events: readonly JsonObject[],
  receipt: JsonObject,
  identity: SettlementIdentity,
): JsonObject | null {
  const continuation = (event: JsonObject): boolean => isHeartbeatLeaseReadiness(event)
    || details(event).settlement_receipt_revision === "lease_takeover"
    || details(event).settlement_receipt_revision === "completed_lease_takeover";
  if (!continuation(receipt)) return receipt;
  // Readiness appends to the same Turn; only its original positive work
  // admission can serve as validation. Follow durable links toward that root.
  let validation = receipt;
  for (let index = events.lastIndexOf(receipt) - 1; index >= 0; index -= 1) {
    const event = events[index]!;
    const lineage = jsonObject(validation.causality);
    const parentId = optionalString(lineage?.source_event_id);
    if (parentId === null || lineage?.caused_by !== parentId) return null;
    if (event.event_id !== parentId) continue;
    const fact = heartbeatReceiptFactFromEvent(event);
    if (event.event_kind !== "quota_should_run" ||
        event.goal_id !== identity.goal_id || event.agent_id !== identity.agent_id ||
        fact.run_id !== identity.turn_instance_id || fact.todo_id !== identity.todo_id ||
        !effectIdsMatch(fact.settlement_effect_id, identity.effect_id)) return null;
    validateHeartbeatTakeoverParent(validation, event, identity);
    if (!continuation(event)) return event;
    validation = event;
  }
  return null;
}

function writebackResult(
  identity: SettlementIdentity,
  run: JsonObject | null,
  event: JsonObject | null,
): SettlementResult<JsonObject> {
  if (!run || !event) {
    return settlementFailed<JsonObject>({
      kind: "writeback_missing",
      step_kind: "durable_writeback",
      reason:
        "matching accountable refresh-state receipt is missing for the original settlement identity",
    });
  }
  const eventId = optionalString(event.event_id);
  return settlementPure(run, [settlementReceipt(
    identity,
    "durable_writeback",
    eventId ? `rollout_event:${eventId}` : null,
  )]);
}

function spendResult(
  identity: SettlementIdentity,
  run: JsonObject | null,
  event: JsonObject | null,
): SettlementResult<JsonObject> {
  if (!run || !event) {
    return settlementFailed<JsonObject>({
      kind: "receipt_missing",
      step_kind: "quota_spend",
      reason: "matching quota spend receipt is missing",
    });
  }
  const eventId = optionalString(event.event_id);
  return settlementPure(run, [settlementReceipt(
    identity,
    "quota_spend",
    eventId ? `rollout_event:${eventId}` : null,
  )]);
}

function isLifecycleOnlySuccessorReplanAdmission(
  turnEvents: readonly JsonObject[],
  identity: SettlementIdentity,
  heartbeatReceipt: JsonObject | null,
): boolean {
  if (identity.binding_kind !== "todo" || identity.todo_id === null) return false;
  const hbDetails = jsonObject(heartbeatReceipt?.details);
  if (
    heartbeatReceipt === null ||
    hbDetails === null ||
    heartbeatReceipt.status !== "successor_replan_required" ||
    (hbDetails.interaction_mode != null && hbDetails.interaction_mode !== "successor_replan_required") ||
    hbDetails.delivery_allowed !== false ||
    hbDetails.closeout_required === true ||
    hbDetails.host_dispatch_turn_key != null
  ) {
    return false;
  }
  for (const ev of turnEvents) {
    if (
      ev.event_kind !== "quota_should_run" ||
      optionalString(ev.goal_id) !== identity.goal_id ||
      optionalString(ev.agent_id) !== identity.agent_id ||
      optionalString(ev.run_id) !== identity.turn_instance_id
    ) {
      continue;
    }
    const evDetails = jsonObject(ev.details);
    if (
      evDetails === null ||
      ev.status === "normal_run" ||
      evDetails.delivery_allowed === true ||
      evDetails.closeout_required === true ||
      evDetails.host_dispatch_turn_key != null
    ) {
      return false;
    }
  }
  return true;
}

/** Historical completions recorded under a non-delivery successor_replan_required
 * Turn (closeout_required=false) never owed writeback or quota spend receipts.
 * Fail closed for any delivery-admitted, closeout-required, dispatched,
 * partially accounted, or unverified Turn so normal spend gates stay strict. */
export function isHistoricalNonCloseoutSuccessorReplanCompletion(
  turnEvents: readonly JsonObject[],
  identity: SettlementIdentity,
  heartbeatReceipt: JsonObject | null,
  completionEvent: JsonObject | null,
  writebackEvent: JsonObject | null,
  spendEvent: JsonObject | null,
  writebackRun: JsonObject | null,
  spendRun: JsonObject | null,
): boolean {
  if (!isLifecycleOnlySuccessorReplanAdmission(turnEvents, identity, heartbeatReceipt)) return false;
  if (
    writebackEvent !== null ||
    spendEvent !== null ||
    writebackRun !== null ||
    spendRun !== null
  ) {
    return false;
  }
  const completionDetails = jsonObject(completionEvent?.details);
  const validCompletionStatus =
    completionEvent?.status === "done" ||
    (completionEvent?.status === "terminal_no_followup" && completionDetails?.no_followup === true);
  return (
    completionEvent !== null &&
    completionEvent.event_kind === "todo_complete" &&
    validCompletionStatus &&
    optionalString(completionEvent.todo_id) === identity.todo_id &&
    optionalString(completionEvent.agent_id) === identity.agent_id &&
    optionalString(completionEvent.run_id) === identity.turn_instance_id &&
    optionalString(completionDetails?.settlement_effect_id) === identity.effect_id
  );
}

function terminalResult(
  identity: SettlementIdentity,
  event: JsonObject | null,
): SettlementResult<JsonObject> {
  if (!event || details(event).no_followup !== true) {
    return settlementFailed<JsonObject>({
      kind: "receipt_missing",
      step_kind: "terminal_closeout",
      reason: "matching terminal no-follow-up closeout receipt is missing",
    });
  }
  const eventId = optionalString(event.event_id);
  return settlementPure(event, [settlementReceipt(
    identity,
    "terminal_closeout",
    eventId ? `rollout_event:${eventId}` : null,
  )]);
}

function inferPersistedIdentity(
  runs: readonly JsonObject[],
  goalId: string,
  agentId: string,
  requestedTodoId: string | null,
  allowUnboundBinding: boolean,
): SettlementResult<JsonObject> | null {
  for (const run of [...runs].reverse()) {
    const runAgentId = normalizeAgentId(run.agent_id);
    if (runAgentId && runAgentId !== agentId) continue;
    const classification = String(run.classification ?? "").trim();
    if (
      classification === "quota_slot_voided" ||
      classification === "quota_scheduler_ack" ||
      (classification === "quota_monitor_poll" && !isMaterialMonitorPoll(run)) ||
      (classification === "state_refreshed" &&
        !isTurnScopedSettlementOutcome(
          run.delivery_outcome,
          run.progress_observation,
          normalizeTodoId(run.todo_id) ??
            normalizeReplanObligationId(run.replan_obligation_id),
        ))
    ) {
      continue;
    }
    if (
      classification !== "quota_slot_spent" &&
      !isTurnScopedSettlementOutcome(
        run.delivery_outcome,
        run.progress_observation,
        normalizeTodoId(run.todo_id) ??
          normalizeReplanObligationId(run.replan_obligation_id),
      )
    ) {
      return null;
    }
    const candidateAgentId = normalizeAgentId(run.agent_id);
    if (allowUnboundBinding && candidateAgentId !== agentId) {
      return failedIdentity(
        "persisted settlement identity mismatch: accountable run is not bound to the requesting Agent",
        "identity_mismatch",
      );
    }
    const persisted = jsonObject(run.settlement_identity) ?? {};
    let todoId = normalizeTodoId(run.todo_id);
    let replanObligationId = normalizeReplanObligationId(
      run.replan_obligation_id,
    );
    if (requestedTodoId) {
      if (todoId !== requestedTodoId) return null;
      replanObligationId = null;
    } else {
      if (!allowUnboundBinding || Object.keys(persisted).length === 0) {
        return failedIdentity(
          "unbound visible-goal settlement recovery requires a fully typed persisted identity",
          "identity_mismatch",
        );
      }
      const persistedTodoId = normalizeTodoId(persisted.todo_id);
      const persistedReplanObligationId = normalizeReplanObligationId(
        persisted.replan_obligation_id,
      );
      if (Boolean(persistedTodoId) === Boolean(persistedReplanObligationId)) {
        return failedIdentity(
          "persisted settlement identity must contain exactly one Todo or autonomous replan binding",
          "identity_mismatch",
        );
      }
      if (todoId !== persistedTodoId) {
        return failedIdentity(
          "persisted settlement identity mismatch: Todo binding differs from the accountable run",
          "identity_mismatch",
        );
      }
      if (replanObligationId !== persistedReplanObligationId) {
        return failedIdentity(
          "persisted settlement identity mismatch: autonomous replan binding differs from the accountable run",
          "identity_mismatch",
        );
      }
      todoId = persistedTodoId;
      replanObligationId = persistedReplanObligationId;
    }
    const turnInstanceId = optionalString(run.turn_instance_id);
    if (!turnInstanceId) {
      return allowUnboundBinding
        ? failedIdentity(
          "persisted settlement identity mismatch: turn_instance_id differs from the accountable run",
          "identity_mismatch",
        )
        : null;
    }
    const identity = settlementIdentity({
      goal_id: goalId,
      agent_id: agentId,
      todo_id: todoId,
      turn_instance_id: turnInstanceId,
      replan_obligation_id: replanObligationId,
    });
    const expectedIdentity = settlementIdentityPayload(identity);
    if (
      allowUnboundBinding &&
      optionalString(persisted.turn_instance_id) !== turnInstanceId
    ) {
      return failedIdentity(
        "persisted settlement identity mismatch: turn_instance_id differs from the accountable run",
        "identity_mismatch",
      );
    }
    for (const [field, expected] of Object.entries(expectedIdentity)) {
      const actual = optionalString(persisted[field]);
      if (
        (allowUnboundBinding && actual !== expected) ||
        (!allowUnboundBinding && actual && actual !== expected)
      ) {
        return failedIdentity(
          `persisted settlement identity mismatch: ${field} is ${actual ?? "missing"} but expected ${expected}`,
          "identity_mismatch",
        );
      }
    }
    return settlementPure(settlementIdentityPayload(identity));
  }
  return null;
}

function failedIdentity(
  reason: string,
  kind:
    | "invalid_identity"
    | "identity_mismatch"
    | "receipt_missing"
    | "receipt_unbound",
  details?: JsonObject,
) {
  return settlementFailed<JsonObject>({
    kind,
    step_kind: "validation",
    reason,
    ...(details ? { details } : {}),
  });
}

function resolveIdentity(
  request: ReadbackRequest,
  events: readonly JsonObject[],
  runs: readonly JsonObject[],
  owedPriorTurn: OwedPriorTurnLookup | null,
): SettlementResult<JsonObject> | null {
  let agentId = normalizeAgentId(request.agent_id);
  let todoId = normalizeTodoId(request.todo_id);
  let replanObligationId = normalizeReplanObligationId(
    request.replan_obligation_id,
  );
  let turnInstanceId = request.turn_instance_id;
  let requestSubject = null;
  let workLaneObligationId: string | null = null;
  if (!todoId && !replanObligationId && agentId && turnInstanceId) {
    try {
      const original = effectiveHeartbeatReceipt(events, {goal_id: request.goal_id, agent_id: agentId, turn_instance_id: turnInstanceId});
      const fact = original ? heartbeatReceiptFactFromEvent(original) : null;
      requestSubject = executionRequestSubject(fact?.request_subject ?? null);
      workLaneObligationId = normalizeWorkLaneObligationId(fact?.work_lane_obligation_id ?? null);
    } catch (error) {
      return failedIdentity((error as Error).message, "identity_mismatch");
    }
  }
  if (request.infer_turn_instance_id) {
    if (
      !agentId ||
      replanObligationId ||
      (!todoId && !request.allow_unbound_binding)
    ) return null;
    const inferred = inferPersistedIdentity(
      runs,
      request.goal_id,
      agentId,
      todoId,
      request.allow_unbound_binding,
    );
    if (inferred === null) return null;
    if (inferred.failure || inferred.value === null) return inferred;
    todoId = normalizeTodoId(inferred.value.todo_id);
    replanObligationId = normalizeReplanObligationId(
      inferred.value.replan_obligation_id,
    );
    turnInstanceId = optionalString(inferred.value.turn_instance_id);
  }
  if (turnInstanceId && !TURN_INSTANCE_ID_PATTERN.test(turnInstanceId)) {
    return failedIdentity(
      "turn_instance_id must be 1-128 public-safe letters, numbers, or ._:-",
      "invalid_identity",
    );
  }
  if (request.resolve_original_binding && agentId && turnInstanceId) {
    // Resolve only this exact Turn's committed guard. This is a read, never
    // the guard's binder, a current-Todo selection or a latest-run inference.
    let guard: JsonObject | null;
    try {
      guard = effectiveHeartbeatReceipt(events, {
        goal_id: request.goal_id, agent_id: agentId, turn_instance_id: turnInstanceId,
      });
    } catch (error) {
      return failedIdentity((error as Error).message, "identity_mismatch");
    }
    if (!guard) return failedIdentity("matching Turn guard is missing", "receipt_missing");
    const fact = heartbeatReceiptFactFromEvent(guard);
    const originalTodoId = normalizeTodoId(fact.todo_id);
    const originalReplanId = normalizeReplanObligationId(fact.replan_obligation_id);
    const originalWorkLaneId = normalizeWorkLaneObligationId(fact.work_lane_obligation_id);
    const retainedTodoId = normalizeTodoId(
      details(guard).pending_action_selection_todo_id,
    );
    if (!originalTodoId && !originalReplanId && !requestSubject && !originalWorkLaneId) {
      if (todoId === null && replanObligationId === null) {
        return failedIdentity("the original Turn guard has no settlement binding", "receipt_unbound");
      }
    } else {
      const requestedTodoMatchesOriginal = request.todo_id === null ||
        (todoId !== null && (
          todoId === originalTodoId ||
          (originalReplanId !== null && todoId === retainedTodoId)
        ));
      if (!requestedTodoMatchesOriginal ||
          (request.replan_obligation_id !== null &&
            (replanObligationId === null || replanObligationId !== originalReplanId))) {
        return failedIdentity(
          "settlement binding does not match: requested binding differs from the original Turn guard",
          "identity_mismatch",
        );
      }
      todoId = originalTodoId;
      replanObligationId = originalReplanId;
      workLaneObligationId = originalWorkLaneId;
    }
  }
  if (!agentId || !turnInstanceId || [todoId, replanObligationId, requestSubject, workLaneObligationId].filter(Boolean).length !== 1) {
    return failedIdentity(
      "turn-scoped settlement requires agent_id, turn_instance_id, and exactly one todo_id, replan_obligation_id, request_subject, or work_lane_obligation_id",
      "invalid_identity",
    );
  }
  const identity = settlementIdentity({
    goal_id: request.goal_id,
    agent_id: agentId,
    todo_id: todoId,
    turn_instance_id: turnInstanceId,
    replan_obligation_id: replanObligationId,
    request_subject: requestSubject,
    work_lane_obligation_id: workLaneObligationId,
  });
  let receiptEvent: JsonObject | null;
  try {
    receiptEvent = effectiveHeartbeatReceipt(events, identity);
  } catch (error) {
    return failedIdentity((error as Error).message, "identity_mismatch");
  }
  if (!receiptEvent) {
    return failedIdentity(
      "matching quota should-run heartbeat receipt is missing; rerun the guard with the same turn_instance_id",
      "receipt_missing",
    );
  }
  const receiptDetails = details(receiptEvent);
  const receiptTodoId = normalizeTodoId(receiptDetails.todo_id);
  const receiptReplanObligationId = normalizeReplanObligationId(
    receiptDetails.replan_obligation_id,
  );
  const receiptWorkLaneObligationId = normalizeWorkLaneObligationId(
    receiptDetails.work_lane_obligation_id,
  );
  if (receiptTodoId === null && receiptReplanObligationId === null && receiptWorkLaneObligationId === null && heartbeatReceiptFactFromEvent(receiptEvent).request_subject == null) {
    // A same-turn guard that ran before any work item was chosen commits a
    // receipt with no settlement binding, and the documented wake order (guard,
    // then select) produces exactly that state. This read model never binds --
    // the guard's own same-turn reconciliation owns that, so there is one
    // binder rather than two -- which means the caller has to be told the state
    // and the exact repair instead of being handed a binding mismatch it cannot
    // act on. The state also gets its own failure kind, so a consumer can branch
    // on the missing binding without reading details.binding_kind: the receipt
    // exists and is well-formed here, which is not what identity_mismatch means.
    //
    // A Turn whose explicit choice the guard already deferred is a different
    // state with a different repair: rebinding through `--todo-id` re-enters the
    // same preemption and defers again, while the guard's argument-less reentry
    // binds the preemption it is actually holding. Naming the wrong command
    // costs the caller a turn, so the repair is chosen from the retained
    // selection the guard recorded.
    //
    // Neither rebind can succeed while an earlier Turn of this Agent owes its
    // closeout: the guard preempts selection with that Turn's recovery and
    // replays it for every later Turn. Both repairs above then only replay, so
    // the owed Turn is named from the same candidate rule the guard applies.
    const deferredSelectionTodoId = normalizeTodoId(
      receiptDetails.pending_action_selection_todo_id,
    );
    const owed = owedPriorTurn?.(identity.agent_id, turnInstanceId) ?? null;
    const repair = owed !== null
      ? `an earlier Turn owes its closeout (turn_instance_id ${owed.prior_turn_instance_id}, ` +
        `${owed.binding_kind} ${owed.binding_id}, missing ${owed.missing_receipts.join(", ")}), ` +
        "so the guard replays that recovery instead of binding this turn and a " +
        "rebind of this turn cannot succeed; settle the earlier Turn first by " +
        `following the guard's ${PRIOR_TURN_RECOVERY_ACTIONS_REF} ` +
        `(quota should-run --turn-instance-id ${turnInstanceId} returns them), ` +
        "then rerun the guard for this turn and settle with the identity it returns"
      : deferredSelectionTodoId === null
      ? "rebind it through the guard's same-turn reconciliation, then settle: " +
        "quota should-run --turn-instance-id " +
        `${turnInstanceId} --todo-id ${identity.todo_id ?? "<todo_id>"}`
      : "the guard deferred this turn's explicit selection instead of binding " +
        "it, so rerun the guard for the same turn without --todo-id (which " +
        "binds the preemption it is holding), then settle with the identity it " +
        `returns: quota should-run --turn-instance-id ${turnInstanceId}`;
    return failedIdentity(
      "the quota should-run receipt for this turn carries no settlement binding " +
        `yet (turn_instance_id ${turnInstanceId}); ${repair}`,
      "receipt_unbound",
      {
        binding_kind: "unbound",
        requested_binding_kind: identity.binding_kind,
        turn_instance_id: turnInstanceId,
        ...(deferredSelectionTodoId === null
          ? {}
          : { deferred_selection_todo_id: deferredSelectionTodoId }),
        ...(owed === null ? {} : {
          owed_prior_turn: owed,
          recovery_actions_ref: PRIOR_TURN_RECOVERY_ACTIONS_REF,
        }),
      },
    );
  }
  if (
    receiptTodoId !== identity.todo_id ||
    receiptReplanObligationId !== identity.replan_obligation_id ||
    receiptWorkLaneObligationId !== (identity.work_lane_obligation_id ?? null)
  ) {
    return failedIdentity(
      "settlement binding does not match the original quota guard: " +
        `receipt todo=${receiptTodoId ?? "missing"}, replan_obligation_id=` +
        `${receiptReplanObligationId ?? "missing"}, work_lane_obligation_id=` +
        `${receiptWorkLaneObligationId ?? "missing"}, requested todo=` +
        `${identity.todo_id ?? "missing"}, replan_obligation_id=` +
        `${identity.replan_obligation_id ?? "missing"}, work_lane_obligation_id=` +
        `${identity.work_lane_obligation_id ?? "missing"}`,
      "identity_mismatch",
    );
  }
  const receiptEffectId = optionalString(receiptDetails.settlement_effect_id);
  if (!effectIdsMatch(receiptEffectId, identity.effect_id)) {
    return failedIdentity(
      "settlement effect does not match the original quota guard: " +
        `receipt effect is ${receiptEffectId} but expected ${identity.effect_id}`,
      "identity_mismatch",
    );
  }
  const validationEvent = heartbeatValidationEvent(events, receiptEvent, identity);
  if (validationEvent === null) {
    return failedIdentity("matching work admission is missing for Turn readiness", "receipt_missing");
  }
  const eventId = optionalString(validationEvent.event_id);
  return settlementPure(
    settlementIdentityPayload(identity),
    [settlementReceipt(identity, "validation", eventId ? `rollout_event:${eventId}` : null)],
  );
}

function bundle(result: SettlementResult, includeRecordBody = true): ResultBundle {
  return {result: includeRecordBody ? result : {...result, value: null},
    payload: settlementResultPayload(result)};
}

function failedAfterIdentity(
  identityResult: SettlementResult<JsonObject>,
): SettlementResult<JsonObject> {
  return identityResult.failure
    ? { value: null, receipts: [...identityResult.receipts], failure: { ...identityResult.failure } }
    : settlementFailed({
      kind: "invalid_identity",
      step_kind: "validation",
      reason: "quota settlement readback has no identity",
    });
}

function failedReadback(
  identityResult: SettlementResult<JsonObject>,
): JsonObject {
  const downstreamFailure = failedAfterIdentity(identityResult);
  const terminalFailure = settlementFailed<JsonObject>({
    kind: "receipt_missing",
    step_kind: "terminal_closeout",
    reason: "matching terminal no-follow-up closeout receipt is missing",
  });
  return {
    schema_version: QUOTA_SETTLEMENT_READBACK_RESULT_SCHEMA,
    found: true,
    identity: bundle(identityResult),
    writeback: bundle(downstreamFailure),
    spend: bundle(downstreamFailure),
    delivery: bundle(downstreamFailure),
    settlement: bundle(downstreamFailure),
    terminal_closeout: bundle(terminalFailure),
    terminal_settlement: bundle(downstreamFailure),
    progress: settlementProgress(identityResult, downstreamFailure, downstreamFailure, null, null),
    workspace_causality: null,
    semantic_replan_guard: null,
    writeback_run: null,
    spend_run: null,
    heartbeat_receipt: null,
    writeback_event: null,
    spend_event: null,
    completion_event: null,
    monitor_phase: null,
    replay_phase: null,
    refresh_recovery: null,
    native_child_admission: null,
  };
}

/**
 * The newest prior Turn of this Agent whose closeout is still owed, by the
 * candidate and missing-receipt rule the guard's preflight applies to the same
 * snapshot. Each candidate is read back under its own binding, which is never
 * unbound, so the nested read never asks this question again.
 */
function owedPriorTurnFromSnapshot(
  request: ReadbackRequest,
  snapshot: QuotaSettlementReadbackSnapshot,
  agentId: string,
  turnInstanceId: string | null,
  options?: { includeUnwrittenReplans: boolean },
): OwedPriorTurn | null {
  const receipts = heartbeatReceiptsFromEvents(snapshot.events, request.goal_id, agentId)
    .filter((event) => quotaOwnerOwnsProjection(request.owner, event.goal_ref));
  const { candidates } = selectCloseoutCandidates(
    receipts,
    request.goal_id,
    agentId,
    turnInstanceId,
    options,
  );
  const closeoutScope = {runtimeRoot: request.runtime_root, goalId: request.goal_id, agentId};
  for (const check of candidates) {
    const selected = check.candidate;
    // A committed monitor poll is its own exact no-spend closeout. This is the
    // same acceptance rule the next-Turn preflight applies; using only the
    // advancement writeback/spend chain here incorrectly made every later
    // Turn wait forever on a monitor that had already settled.
    const monitorPoll = selected.binding_kind === "todo"
      ? committedMonitorPollFromSnapshot(snapshot, {
        goal_id: request.goal_id,
        agent_id: agentId,
        turn_instance_id: selected.prior_turn_instance_id,
        todo_id: selected.binding_id,
      }, request.owner)
      : null;
    const missingReceipts = monitorPoll === null
      ? assessCloseoutReceipts(readQuotaSettlementFromRequest(
        {
          ...request,
          agent_id: agentId,
          ...candidateReadbackBinding(selected),
          infer_turn_instance_id: false,
          allow_unbound_binding: false,
          resolve_original_binding: false,
          pending_closeout: false,
          refresh_retry: null,
          heartbeat_reentry_guard: null,
        },
        snapshot,
        {nameOwedPriorTurn: false, priorCloseout: true},
      ), check, closeoutScope)?.missingReceipts
      : null;
    if (missingReceipts != null) {
      return { ...selected, missing_receipts: missingReceipts };
    }
  }
  return null;
}

/** Resolve pending recovery without another provider read or a latest-Run heuristic. */
function readPendingCloseoutFromRequest(
  request: ReadbackRequest,
  snapshot: QuotaSettlementReadbackSnapshot,
): JsonObject {
  const explicitAgentId = normalizeAgentId(request.agent_id);
  if (explicitAgentId === null) {
    throw new EffectRuntimeRequestError("pending closeout requires an explicit Agent");
  }
  const notFound = {schema_version: QUOTA_SETTLEMENT_READBACK_RESULT_SCHEMA, found: false};
  const turn = request.turn_instance_id ?? owedPriorTurnFromSnapshot(
    request, snapshot, explicitAgentId, null, { includeUnwrittenReplans: true },
  )?.prior_turn_instance_id;
  if (!turn) return notFound;
  // Selection, original binding validation and receipt progress share this
  // immutable snapshot and admitted owner. Maintenance Run classifications
  // cannot conceal the guard's debt or select another Agent's work.
  const result = readQuotaSettlementFromRequest({...request, turn_instance_id: turn,
    pending_closeout: false, resolve_original_binding: true}, snapshot,
    {nameOwedPriorTurn: request.turn_instance_id !== null, priorCloseout: true});
  const identity = jsonObject(jsonObject(jsonObject(result.identity)?.result)?.value);
  const admission = jsonObject(result.native_child_admission);
  const originalReceipt = jsonObject(result.heartbeat_receipt);
  const workAdmitted = originalReceipt !== null &&
    heartbeatReceiptFactFromEvent(originalReceipt).settlement_effect_id !== null &&
    (admission?.report_permission === "new_operation" ||
    admission?.report_permission === "existing_operation_only") &&
    (!identity?.replan_obligation_id ||
      jsonObject(result.semantic_replan_guard)?.selected_obligation_id === identity.replan_obligation_id);
  const partialSettlement = [result.writeback, result.spend].some(step =>
    jsonObject(jsonObject(step)?.payload)?.ok === true);
  // Binding a candidate is not work admission. Reuse the receipt owner's
  // qualified work facts, while retaining verified partial commits even if
  // the original guard did not admit new work. Identity failures stay visible.
  if (identity !== null && !workAdmitted && !partialSettlement) return notFound;
  if (jsonObject(jsonObject(result.settlement)?.payload)?.ok === true ||
      (identity?.todo_id && committedMonitorPollFromSnapshot(snapshot, {
        goal_id: request.goal_id, agent_id: explicitAgentId, turn_instance_id: turn,
        todo_id: String(identity.todo_id),
      }, request.owner) !== null)) return notFound;
  return result;
}

function readQuotaSettlementFromRequest(
  request: ReadbackRequest,
  snapshot: QuotaSettlementReadbackSnapshot,
  {nameOwedPriorTurn = true, matchedSpend, includeOriginalPreparedReceipt, priorCloseout}: {
    nameOwedPriorTurn?: boolean;
    matchedSpend?: MatchedSpendRecords;
    includeOriginalPreparedReceipt?: boolean;
    priorCloseout?: boolean;
  } = {},
): JsonObject {
  if (
    snapshot.runtimeRoot !== request.runtime_root ||
    snapshot.goalId !== request.goal_id
  ) {
    throw new EffectRuntimeRequestError(
      "settlement snapshot does not match the readback request",
      "settlement_snapshot_scope_mismatch",
    );
  }
  const explicitAgentId = normalizeAgentId(request.agent_id);
  if (request.pending_closeout) return readPendingCloseoutFromRequest(request, snapshot);
  // Only latest-Turn inference needs the full run history. Explicit readback
  // must use the existing Turn indexes before applying the Goal owner fence;
  // otherwise a batch over N Turns repeatedly scans all N receipts.
  const ownerRuns = request.infer_turn_instance_id
    ? snapshot.runs.filter((run) => quotaOwnerOwnsProjection(request.owner, run.goal_ref))
    : [];
  const explicitEvents = !request.infer_turn_instance_id &&
      explicitAgentId !== null && request.turn_instance_id !== null
    ? indexedEvents(
      snapshot,
      request.goal_id,
      explicitAgentId,
      request.turn_instance_id,
    ).filter((event) =>
      quotaOwnerOwnsProjection(request.owner, event.goal_ref)
    )
    : snapshot.events.filter((event) => quotaOwnerOwnsProjection(request.owner, event.goal_ref));
  const identityResult = resolveIdentity(
    request,
    explicitEvents,
    ownerRuns,
    nameOwedPriorTurn
      ? (agentId, turnInstanceId) =>
        owedPriorTurnFromSnapshot(request, snapshot, agentId, turnInstanceId)
      : null,
  );
  if (identityResult === null) {
    return {
      schema_version: QUOTA_SETTLEMENT_READBACK_RESULT_SCHEMA,
      found: false,
    };
  }
  if (identityResult.failure || identityResult.value === null) {
    return failedReadback(identityResult);
  }

  const identity = settlementIdentity({
    goal_id: String(identityResult.value.goal_id),
    agent_id: String(identityResult.value.agent_id),
    todo_id: optionalString(identityResult.value.todo_id),
    turn_instance_id: String(identityResult.value.turn_instance_id),
    replan_obligation_id: optionalString(identityResult.value.replan_obligation_id),
    request_subject: executionRequestSubject(identityResult.value.request_subject),
    work_lane_obligation_id: normalizeWorkLaneObligationId(identityResult.value.work_lane_obligation_id),
  });
  const events = indexedEvents(
    snapshot,
    identity.goal_id,
    identity.agent_id,
    identity.turn_instance_id,
  ).filter((event) =>
    quotaOwnerOwnsProjection(request.owner, event.goal_ref)
  );
  const runs = indexedRuns(snapshot, identity).filter((run) =>
    quotaOwnerOwnsProjection(request.owner, run.goal_ref)
  );
  const heartbeatReceipt = effectiveHeartbeatReceipt(events, identity);
  const admissionReceipt = admissionHeartbeatReceipt(events, identity);
  if (heartbeatReceipt === null) {
    return failedReadback(
      failedIdentity(
        "matching quota should-run heartbeat receipt disappeared during settlement readback",
        "receipt_missing",
      ),
    );
  }
  const receiptDetails = details(heartbeatReceipt);
  // Read the first bound admission. A same-Turn recheck or lease renewal
  // must not make its current directory the original Inbox workspace.
  const admittedDirectory = admissionReceipt === null ? undefined : details(admissionReceipt).admitted_directory_sha256;
  if (receiptDetails.takeover_original_event_id !== undefined && heartbeatValidationEvent(events, heartbeatReceipt, identity) === null) {
    throw new EffectRuntimeRequestError("lease takeover original admission is unavailable", "malformed_settlement_state");
  }
  const preparedLease = heartbeatPreparedLease(receiptDetails);
  const claimAdmission = preparedLease === null
    ? admittedClaimLeaseEpoch(admissionReceipt, identity.todo_id)
    : {claimLeaseEpoch: null, legacyClaimOnlyAdmission: false};
  const claimLeaseEpoch = claimAdmission.claimLeaseEpoch;
  const legacyClaimOnlyAdmission = claimAdmission.legacyClaimOnlyAdmission;
  if (Object.hasOwn(receiptDetails, "prepared_lease_required") && receiptDetails.prepared_lease_required !== true) {
    throw new EffectRuntimeRequestError("Turn readiness requirement is malformed", "malformed_settlement_state");
  }
  if (conflictingRunBinding(snapshot, identity, request.owner, runs)) {
    return failedReadback(failedIdentity("a Run claiming this effect names a different settlement binding", "identity_mismatch"));
  }
  const writebackRun = findWriteback(runs, identity);
  const writebackEvent = findStepEvent(events, identity, "refresh_state");
  const spendRun = findSpend(
    spendCandidateRuns(snapshot, identity, runs).filter((run) =>
      quotaOwnerOwnsProjection(request.owner, run.goal_ref)
    ),
    identity,
  );
  const spendEvent = findStepEvent(events, identity, "quota_spend");
  if (matchedSpend) {
    matchedSpend.run = spendRun;
    matchedSpend.receipt = spendEvent;
    matchedSpend.admissionSource = receiptDetails.quota_spend_source;
  } else if (priorCloseout && spendRun !== null && spendEvent !== null) {
    // Snapshot readers cannot open every historical debit artifact. Still
    // reject explicit contradictions before a prior Turn can clear the gate.
    // Exact reads below check the committed artifact under the accounting lock.
    const conflict = admissionSpendConflict(receiptDetails.quota_spend_source, spendReceiptTerms(spendEvent));
    if (conflict !== null) throw new EffectRuntimeRequestError(conflict, "malformed_settlement_state");
  }
  const completionEvent = findStepEvent(events, identity, "todo_complete");
  if (
    receiptDetails.settlement_receipt_revision === "completed_lease_takeover" &&
    (completionEvent === null || receiptDetails.takeover_completion_event_id !== completionEvent.event_id)
  ) {
    throw new EffectRuntimeRequestError("completed lease takeover completion receipt mismatch", "malformed_settlement_state");
  }
  const supersedeEvent = findStepEvent(events, identity, "todo_supersede");
  // This admission could retire the deferred Todo but could not execute it.
  // Qualify only the exact committed lifecycle result, with no execution preparation.
  const successorSupersedeWriteback = supersedeEvent?.status === "done" &&
    optionalString(supersedeEvent.todo_id) === identity.todo_id &&
    completionEvent === null &&
    receiptDetails.should_run === true &&
    receiptDetails.closeout_required === false &&
    preparedLease === null &&
    receiptDetails.prepared_lease_required !== true &&
    isLifecycleOnlySuccessorReplanAdmission(events, identity, heartbeatReceipt);
  const executionLoss = writebackRun !== null && (
    writebackRun.classification === "execution_loss_closeout" ||
    writebackRun.execution_loss_closeout !== undefined || writebackRun.execution_loss_commit !== undefined ||
    jsonObject(writebackRun.blocked_retry)?.schema_version === EXECUTION_LOSS_CLOSEOUT_SCHEMA);
  const readsNextActionBasis = identity.binding_kind === "todo" &&
    typeof request.refresh_retry?.mutation?.next_action === "string";
  const originalPreparedReceipt = executionLoss || includeOriginalPreparedReceipt || readsNextActionBasis
    ? heartbeatValidationEvent(events, heartbeatReceipt, identity) : null;
  const nextActionBasis = readsNextActionBasis && originalPreparedReceipt
    ? details(originalPreparedReceipt).admission_next_action_basis : undefined;
  if (nextActionBasis !== undefined && (typeof nextActionBasis !== "string" || !ENVELOPED_SHA256_PATTERN.test(nextActionBasis))) {
    throw new EffectRuntimeRequestError("Turn admission Next Action basis is malformed", "malformed_settlement_state");
  }
  if (executionLoss && writebackRun !== null) {
    const closeout = jsonObject(writebackRun.execution_loss_closeout);
    const commit = jsonObject(writebackRun.execution_loss_commit);
    const permittedRunFields = ["generated_at", "goal_id", "agent_id", "todo_id", "turn_instance_id",
      "settlement_identity", "classification", "delivery_outcome", "delivery_batch_scale", "delivery_boundary",
      "progress_observation", "blocked_retry", "execution_loss_closeout", "json_path", "markdown_path",
      "execution_loss_commit", ...(request.owner.kind === "exact_source" ? ["goal_ref"] : [])];
    if (!closeout || !isExecutionLossCloseout(closeout, identity.todo_id)
        || Object.keys(writebackRun).sort().join("|") !== permittedRunFields.sort().join("|")
        || writebackRun.classification !== "execution_loss_closeout"
        || writebackRun.delivery_outcome !== "outcome_gap" || writebackRun.delivery_boundary !== "semantic_closeout"
        || writebackRun.delivery_batch_scale !== "single_surface" || writebackRun.generated_at !== closeout.observed_at
        || closeout.effect_id !== identity.effect_id
        || originalPreparedReceipt === null
        || closeout.original_receipt_event_id !== originalPreparedReceipt.event_id
        || !isDeepStrictEqual(closeout.original_prepared, heartbeatPreparedWorkAdmission(originalPreparedReceipt, identity))
        || jsonObject(closeout.current_control_writer)?.owner !== identity.agent_id
        || closeout.observation_fingerprint !== jsonObject(writebackRun.progress_observation)?.fingerprint
        || !isDeepStrictEqual(writebackRun.blocked_retry, closeout)
        || !commit || Object.keys(commit).sort().join("|") !== ["schema_version", "request_sha256",
          "original_receipt_sha256", "event"].sort().join("|")
        || commit.schema_version !== "quota_execution_loss_closeout_commit_v0"
        || commit.original_receipt_sha256 !== canonicalAuthoritySha256(originalPreparedReceipt)
        || commit.request_sha256 !== canonicalAuthoritySha256({identity: settlementIdentityPayload(identity),
          goal_ref: quotaGoalRef(request.owner), intent: {delivery_outcome: "outcome_gap", delivery_boundary: "semantic_closeout",
            progress_observation: writebackRun.progress_observation}})
        || !isDeepStrictEqual(jsonObject(commit.event)?.details,
          {settlement_effect_id: identity.effect_id, execution_loss_closeout: closeout})
        || (writebackEvent !== null && !isDeepStrictEqual(writebackEvent, commit.event))) {
      throw new EffectRuntimeRequestError("administrative execution-loss receipt differs from original admission",
        "malformed_settlement_state");
    }
  }
  const sideEffectFreeArchival = writebackRun !== null && (
    writebackRun.classification === "side_effect_free_turn_archived" ||
    writebackRun.side_effect_free_turn_archival !== undefined ||
    writebackRun.side_effect_free_archival_commit !== undefined ||
    jsonObject(writebackRun.blocked_retry)?.schema_version === SIDE_EFFECT_FREE_TURN_ARCHIVAL_SCHEMA);
  if (sideEffectFreeArchival && writebackRun !== null) {
    const archival = jsonObject(writebackRun.side_effect_free_turn_archival);
    const commit = jsonObject(writebackRun.side_effect_free_archival_commit);
    const bindingField = identity.binding_kind === "todo" ? "todo_id" : "replan_obligation_id";
    const permittedRunFields = ["generated_at", "goal_id", "agent_id", bindingField, "turn_instance_id",
      "settlement_identity", "classification", "delivery_outcome", "delivery_batch_scale", "delivery_boundary",
      "progress_observation", "blocked_retry", "side_effect_free_turn_archival", "json_path", "markdown_path",
      "side_effect_free_archival_commit", ...(request.owner.kind === "exact_source" ? ["goal_ref"] : [])];
    if (!archival || !isSideEffectFreeTurnArchival(archival, identity.binding_kind, identity.binding_id)
        || Object.keys(writebackRun).sort().join("|") !== permittedRunFields.sort().join("|")
        || writebackRun.classification !== "side_effect_free_turn_archived"
        || writebackRun.delivery_outcome !== "outcome_gap" || writebackRun.delivery_boundary !== "semantic_closeout"
        || writebackRun.delivery_batch_scale !== "single_surface" || writebackRun.generated_at !== archival.observed_at
        || archival.effect_id !== identity.effect_id
        || archival.original_receipt_event_id !== heartbeatReceipt.event_id
        || archival.observation_fingerprint !== jsonObject(writebackRun.progress_observation)?.fingerprint
        || !isTurnScopedSettlementOutcome(writebackRun.delivery_outcome, writebackRun.progress_observation, identity.binding_id)
        || !isDeepStrictEqual(writebackRun.blocked_retry, archival)
        || !commit || Object.keys(commit).sort().join("|") !== ["schema_version", "request_sha256",
          "original_receipt_sha256", "event"].sort().join("|")
        || commit.schema_version !== "quota_side_effect_free_turn_archival_commit_v0"
        || commit.original_receipt_sha256 !== canonicalAuthoritySha256(heartbeatReceipt)
        || commit.request_sha256 !== canonicalAuthoritySha256({identity: settlementIdentityPayload(identity),
          goal_ref: quotaGoalRef(request.owner), trigger: archival.trigger,
          progress_observation: writebackRun.progress_observation})
        || !isDeepStrictEqual(jsonObject(commit.event)?.details,
          {settlement_effect_id: identity.effect_id, side_effect_free_turn_archival: archival})
        || (writebackEvent !== null && !isDeepStrictEqual(writebackEvent, commit.event))) {
      throw new EffectRuntimeRequestError("administrative side-effect-free Turn archival receipt differs from original admission",
        "malformed_settlement_state");
    }
  }
  const accountingStarted = [writebackRun, writebackEvent, spendRun, spendEvent, supersedeEvent]
    .some((receipt) => receipt !== null);
  const closeoutStarted = accountingStarted || completionEvent !== null;

  const writeback = writebackResult(identity, writebackRun, writebackEvent);
  const spend = spendResult(identity, spendRun, spendEvent);
  const semanticReplanGuard = projectSemanticReplanGuard(receiptDetails);
  const missingBlockedReplanQualification = writeback.failure === null && spendRun === null && spendEvent === null &&
    semanticReplanGuard.selected_obligation_id === identity.replan_obligation_id &&
    isUnqualifiedBlockedReplanWriteback(writebackRun, identity);
  // The exact Turn-bound blocked writeback is itself a durable no-spend
  // closeout. It cannot certify Todo completion or become delivery progress.
  // A spend already committed for this identity remains an ordinary spend
  // settlement, so readback never erases a historical debit.
  const blockedNoSpend = writeback.failure === null &&
    spendRun === null && spendEvent === null &&
    ((identity.binding_kind === "todo" &&
      writebackRun !== null && writebackRun.delivery_outcome === "outcome_gap" &&
      isBoundedBlockedRetry(writebackRun.blocked_retry, identity.todo_id) &&
      isTurnScopedSettlementOutcome(
        writebackRun.delivery_outcome,
        writebackRun.progress_observation,
        identity.todo_id,
      )) || (identity.binding_kind === "autonomous_replan" && sideEffectFreeArchival)
      || isAcceptedBlockedReplanWriteback(
        writebackRun, identity, semanticReplanGuard.selected_obligation_id,
      ));
  const retiredNoSpend = writeback.failure === null &&
    spendRun === null && spendEvent === null &&
    isCapabilityRetirementWriteback(writebackRun, identity, semanticReplanGuard.selected_capability_guard);
  const noSpendKind = retiredNoSpend ? "capability_duty_retired_no_spend"
    : blockedNoSpend ? "typed_blocked_writeback_no_spend" : null;
  const terminalCloseout = terminalResult(identity, completionEvent);
  const withWriteback = settlementBindReduce(identityResult, writeback);
  const settled = noSpendKind ? withWriteback : settlementBindReduce(withWriteback, spend);
  const historicalNonCloseoutSuccessorReplan = isHistoricalNonCloseoutSuccessorReplanCompletion(
    events,
    identity,
    heartbeatReceipt,
    completionEvent,
    writebackEvent,
    spendEvent,
    writebackRun,
    spendRun,
  );
  const terminalSettlement = historicalNonCloseoutSuccessorReplan
    ? settlementBindReduce(identityResult, terminalCloseout)
    : settlementBindReduce(settled, terminalCloseout);
  const monitorPoll = committedMonitorPollFromSnapshot(
    snapshot,
    identity,
    request.owner,
  );
  const nestedCausality = typeof receiptDetails.delivery_workspace_causality === "object" &&
      receiptDetails.delivery_workspace_causality !== null &&
      !Array.isArray(receiptDetails.delivery_workspace_causality)
    ? receiptDetails.delivery_workspace_causality
    : null;
  const flatCausality = {
    schema_version: receiptDetails.delivery_workspace_causality_schema_version,
    todo_id: receiptDetails.delivery_workspace_causality_todo_id,
    requirement: receiptDetails.delivery_workspace_requirement,
    source: receiptDetails.delivery_workspace_causality_source,
    reason: receiptDetails.delivery_workspace_causality_reason,
  };
  const workspaceCausality: DeliveryWorkspaceCausality | null =
    normalizeDeliveryWorkspaceCausality(nestedCausality, identity.todo_id) ??
    normalizeDeliveryWorkspaceCausality(flatCausality, identity.todo_id);
  const todoBoundReplan = identity.binding_kind === "todo" &&
    semanticReplanGuard.scope === "turn_guard" &&
    semanticReplanGuard.selected_obligation_id !== null;
  const progressWriteback = writeback.failure === null &&
    isAcceptedProgressWriteback(writebackRun, identity);
  const replanWriteback = writeback.failure === null &&
    isAcceptedReplanWriteback(writebackRun, identity);
  const monitorPhase = receiptBoundMonitorPhase({
    poll_present: monitorPoll !== null,
    material_change: isMaterialMonitorPoll(monitorPoll),
    durable_writeback_present: writeback.failure === null,
    quota_spend_present: spend.failure === null,
    unavailable_attempt_present: blockedNoSpend &&
      isMonitorUnavailableWait(writebackRun?.blocked_retry, identity.todo_id),
  });
  // A committed observation closes its exact Turn independently of whether
  // the monitor still appears in the current Todo frontier. Reuse the monitor
  // reducer so completion, retirement or archival cannot reopen that Turn.
  // Once a durable writeback is verified and quota spend (or its receipt) is
  // still owed, the Turn is settlement_pending regardless of optional boundary
  // or checkpoint flags; completed spends without those proofs remain open.
  const spendPendingAfterWriteback = writeback.failure === null && spend.failure !== null;
  const receiptProgress = settlementProgress(identityResult, writeback, spend, writebackRun, spendRun,
    receiptDetails.quota_spend_source ?? spendRun?.source, noSpendKind);
  const replanProgress = missingBlockedReplanQualification
    ? {...receiptProgress, state: "writeback_required", next_step: "durable_writeback",
      checkpoint_recovery_required: true}
    : receiptProgress;
  // The Run can commit before the CLI records its refresh event. Its original
  // Todo still owes receipt repair even when the Todo itself remains open.
  const pendingTodoReceipt = identity.binding_kind === "todo" && receiptProgress.state === "writeback_receipt_required";
  const receiptPhase = monitorPhase === "settled" ? "settled"
    : pendingTodoReceipt ? "settlement_pending" : receiptBoundReplayPhase({
    binding_kind: identity.binding_kind,
    writeback_completes_binding: todoBoundReplan || noSpendKind !== null || progressWriteback ||
      replanWriteback || spendPendingAfterWriteback,
    completion_receipt_present: completionEvent !== null,
    supersede_receipt_present: supersedeEvent?.status === "done" &&
      optionalString(supersedeEvent.todo_id) === identity.todo_id,
    durable_writeback_present: writeback.failure === null,
    quota_spend_present: spend.failure === null,
    no_spend_closeout_present: noSpendKind !== null,
  });

  // Accounting may be complete while the exact open Todo Turn still owes its
  // explicitly required semantic checkpoint. Never reopen work or debit again.
  const paidMissingCheckpoint = identity.binding_kind === "todo" && receiptPhase === "open" &&
    writeback.failure === null && spend.failure === null && writebackRun?.delivery_outcome === "outcome_progress" &&
    needsCheckpointSupplement(writebackRun.vision_checkpoint);
  // Reuse the refresh owner's supersession fence. Once a later judgment exists
  // the paid original can neither overwrite it nor run its business work again.
  const laterAgentVision = (paidMissingCheckpoint || request.refresh_retry !== null) && writebackRun !== null &&
    snapshot.runs.slice((snapshot.runPositions.get(writebackRun) ?? -1) + 1).some(run =>
      quotaOwnerOwnsProjection(request.owner, run.goal_ref) &&
      run.goal_id === identity.goal_id && run.agent_id === identity.agent_id &&
      (jsonObject(run.agent_vision) !== null || jsonObject(run.vision_checkpoint)?.required === true));
  const progress = paidMissingCheckpoint && !laterAgentVision
    ? {...receiptProgress, checkpoint_recovery_required: true} : replanProgress;
  let replayPhase = receiptPhase;
  if (paidMissingCheckpoint) replayPhase = laterAgentVision ? "settled" : "settlement_pending";

  const refreshDecision = request.refresh_retry === null ? null : refreshRecovery(
    request.refresh_retry, writebackRun, writeback.failure === null,
    workspaceCausality?.requirement, laterAgentVision,
    missingBlockedReplanQualification,
  );
  // A non-material poll need not appear as findWriteback's advancement run.
  // Its exact committed observation still fences an incompatible unavailable
  // claim; retain the normal workspace/vision supplement paths for real polls.
  const recovery = monitorPoll !== null && request.refresh_retry?.delivery_outcome === "outcome_gap" &&
      isTurnScopedSettlementOutcome(request.refresh_retry.delivery_outcome,
        request.refresh_retry.progress_observation, identity.todo_id)
    ? {...refreshDecision, decision: "reject", reason: "committed_writeback_payload_conflict"}
    : refreshDecision;

  // The combined caller consumes controls and receipts after verification.
  // Keep original bodies by default and throughout any pending recovery,
  // including the same Runs carried by the four result bundles. Identity,
  // controls and receipts remain complete; projection cannot settle a Turn.
  const includeRecords = request.include_record_bodies || progress.state !== "settled";
  return {
    schema_version: QUOTA_SETTLEMENT_READBACK_RESULT_SCHEMA,
    found: true,
    identity: bundle(identityResult),
    writeback: bundle(writeback, includeRecords),
    spend: bundle(spend, includeRecords),
    delivery: bundle(withWriteback, includeRecords),
    settlement: bundle(settled, includeRecords),
    terminal_closeout: bundle(terminalCloseout),
    terminal_settlement: bundle(terminalSettlement),
    progress: (executionLoss || sideEffectFreeArchival) && noSpendKind ? {...progress, no_spend: true} : progress,
    workspace_causality: workspaceCausality,
    semantic_replan_guard: semanticReplanGuard,
    writeback_run: includeRecords ? writebackRun : null,
    refresh_recovery: recovery,
    external_delivery: request.refresh_retry === null ? null : refreshExternalDelivery(
      request.refresh_retry.external_delivery ?? null, identity, events,
      recovery?.decision !== "reject" && recovery?.decision !== "repair_receipt",
    ),
    spend_run: includeRecords ? spendRun : null,
    heartbeat_receipt: includeRecords ? heartbeatReceipt : null,
    ...(includeOriginalPreparedReceipt && originalPreparedReceipt &&
      heartbeatPreparedWorkAdmission(originalPreparedReceipt, identity)
      ? {original_prepared_receipt: originalPreparedReceipt} : {}),
    ...(nextActionBasis === undefined ? {} : {admission_next_action_basis: nextActionBasis}),
    ...(preparedLease === null ? {} : {prepared_lease: preparedLease}),
    ...(receiptDetails.prepared_lease_required === true ? {prepared_lease_required: true} : {}),
    ...(claimLeaseEpoch === null ? {} : {claim_lease_epoch: claimLeaseEpoch}),
    ...(legacyClaimOnlyAdmission ? {legacy_claim_only_admission: true} : {}),
    ...(request.inbox_observed_directory_sha256 && admittedDirectory !== undefined
      ? {native_inbox_directory_matches: admittedDirectory === request.inbox_observed_directory_sha256} : {}),
    admission_recorded_at: typeof admissionReceipt?.recorded_at === "string"
      && admissionReceipt.recorded_at.trim() ? admissionReceipt.recorded_at : null,
    admission_event_id: typeof admissionReceipt?.event_id === "string"
      && admissionReceipt.event_id.trim() ? admissionReceipt.event_id : null,
    writeback_event: includeRecords ? writebackEvent : null,
    spend_event: includeRecords ? spendEvent : null,
    completion_event: includeRecords ? completionEvent : null,
    ...(includeRecords && supersedeEvent ? {supersede_event: supersedeEvent} : {}),
    ...(successorSupersedeWriteback ? {successor_supersede_writeback: true} : {}),
    monitor_phase: monitorPhase,
    replay_phase: replayPhase,
    replan_execution_pending: replayPhase === "open" &&
      admitsAutonomousReplan(heartbeatReceipt, heartbeatReceiptFactFromEvent(heartbeatReceipt)),
    successor_replan_pending: replayPhase === "open" &&
      heartbeatReceipt.status === "successor_replan_required" &&
      receiptDetails.should_run === true && receiptDetails.delivery_allowed === false,
    native_child_admission: nativeChildReportAdmission(
      receiptDetails, heartbeatReceipt.status, identity.effect_id, replayPhase,
      closeoutStarted, normalizeReplanObligationId(semanticReplanGuard.selected_obligation_id),
    ),
    ...(request.heartbeat_reentry_guard === null ? {} : {
      heartbeat_reentry_qualification: requalifyHeartbeatReceipt(heartbeatReceipt,
        request.heartbeat_reentry_guard, identity, replayPhase, closeoutStarted,
        !accountingStarted ? completionEvent : null),
    }),
  };
}

export function readQuotaSettlementFromSnapshot(
  value: unknown,
  snapshot: QuotaSettlementReadbackSnapshot,
): JsonObject {
  const request = decodeRequest(value);
  if (request.owner.kind !== "alias") {
    throw new EffectRuntimeRequestError(
      "exact source settlement readback requires live owner admission",
      "quota_source_admission_invalid",
    );
  }
  return readQuotaSettlementFromRequest(request, snapshot);
}

/** Qualify the actual writeback for a Todo Turn from an immutable history
 * snapshot. A history scope only filters receipts and grants no admission. */
export function settledTodoWritebackFromSnapshot(
  snapshot: QuotaSettlementReadbackSnapshot,
  owner: QuotaProjectionScope,
  identity: SettlementIdentity,
): JsonObject | null {
  if (identity.binding_kind !== "todo") return null;
  const request = decodeRequest({
    schema_version: QUOTA_SETTLEMENT_READBACK_REQUEST_SCHEMA,
    runtime_root: snapshot.runtimeRoot, goal_id: identity.goal_id, agent_id: identity.agent_id,
    todo_id: identity.todo_id, turn_instance_id: identity.turn_instance_id,
    infer_turn_instance_id: false, allow_unbound_binding: false,
  });
  const readback = readQuotaSettlementFromRequest({...request, owner}, snapshot, {nameOwedPriorTurn: false});
  if (jsonObject(readback.progress)?.state !== "settled" ||
      readback.replay_phase !== "settled" || readback.monitor_phase === "settled") return null;
  const run = jsonObject(readback.writeback_run);
  return jsonObject(run?.settlement_identity)?.effect_id === identity.effect_id ? run : null;
}

/**
 * Project a legal no-spend replan closeout from the scheduler's fenced rollout view.
 * The scope filters historical receipts and grants no accounting admission.
 */
export async function schedulerReplanHasBlockedCloseout(
  rollout: GoalRolloutEventSnapshot,
  owner: QuotaProjectionScope,
  agentId: string,
  turnInstanceId: string,
): Promise<boolean> {
  const request = decodeRequest({
    schema_version: QUOTA_SETTLEMENT_READBACK_REQUEST_SCHEMA,
    runtime_root: rollout.runtimeRoot,
    goal_id: rollout.goalId,
    agent_id: agentId,
    turn_instance_id: turnInstanceId,
    resolve_original_binding: true,
    infer_turn_instance_id: false,
    allow_unbound_binding: false,
    include_record_bodies: false,
    tolerate_malformed_history: true,
  });
  const snapshot = await readQuotaSettlementSnapshot(rollout.runtimeRoot, rollout.goalId, rollout, true);
  const readback = readQuotaSettlementFromRequest({...request, owner}, snapshot, {nameOwedPriorTurn: false});
  const identity = jsonObject(jsonObject(jsonObject(readback.identity)?.result)?.value);
  const progress = jsonObject(readback.progress);
  return identity?.binding_kind === "autonomous_replan" && readback.replay_phase === "settled" &&
    progress?.state === "settled" && progress.closeout_kind === "typed_blocked_writeback_no_spend";
}

/** Read under a source admission already adopted by the enclosing transaction. */
export function readAdmittedQuotaSettlementFromSnapshot(
  value: unknown,
  snapshot: QuotaSettlementReadbackSnapshot,
  options: {includeOriginalPreparedReceipt?: boolean; priorCloseout?: boolean} = {},
): JsonObject {
  return readQuotaSettlementFromRequest(decodeRequest(value), snapshot, options);
}

/** Read under the parsed owner already admitted by the enclosing transaction. */
export function readQuotaSettlementForAdmittedOwnerFromSnapshot(
  value: unknown,
  owner: QuotaAccountingOwner,
  snapshot: QuotaSettlementReadbackSnapshot,
  options: {includeOriginalPreparedReceipt?: boolean} = {},
): JsonObject {
  return readQuotaSettlementFromRequest(decodeRequest(value, owner), snapshot, options);
}

async function readQuotaSettlementBatchStatus(value: unknown): Promise<JsonObject> {
  const input = requireJsonObject(value, "quota settlement batch status request");
  const runtimeRoot = requireNonEmptyString(input.runtime_root, "runtime_root");
  if (!isAbsolute(runtimeRoot)) {
    throw new EffectRuntimeRequestError("runtime_root must be an absolute path");
  }
  const goalId = requireNonEmptyString(input.goal_id, "goal_id");
  const tolerateMalformed = input.tolerate_malformed_history === true;
  const rawItems = input.items;
  if (!Array.isArray(rawItems) || rawItems.length > MAX_SETTLEMENT_BATCH_STATUS_ITEMS) {
    throw new EffectRuntimeRequestError("items must be a bounded list of settlement status probes");
  }
  if (rawItems.length === 0) {
    return {schema_version: QUOTA_SETTLEMENT_BATCH_STATUS_RESULT_SCHEMA, settled: []};
  }
  const owner = parseQuotaAccountingOwner(input, runtimeRoot, goalId);
  return await withQuotaAccountingOwner(owner, async () => {
    const snapshot = await readQuotaSettlementSnapshot(runtimeRoot, goalId, undefined, tolerateMalformed);
    const settled: boolean[] = [];
    for (const rawItem of rawItems) {
      try {
        const item = requireJsonObject(rawItem, "settlement batch status item");
        const req = decodeRequest({
          schema_version: QUOTA_SETTLEMENT_READBACK_REQUEST_SCHEMA,
          runtime_root: runtimeRoot,
          goal_id: goalId,
          agent_id: item.agent_id ?? null,
          todo_id: item.todo_id ?? null,
          turn_instance_id: item.turn_instance_id ?? null,
          replan_obligation_id: item.replan_obligation_id ?? null,
          infer_turn_instance_id: false,
          allow_unbound_binding: false,
          include_record_bodies: false,
          tolerate_malformed_history: tolerateMalformed,
        }, owner);
        const readback = readQuotaSettlementFromRequest(req, snapshot, {nameOwedPriorTurn: false});
        if (readback.found !== true) {
          settled.push(false);
          continue;
        }
        const progressState = jsonObject(readback.progress)?.state;
        settled.push(
          progressState === "settled"
            || (progressState == null && String(readback.replay_phase ?? "") === "settled"),
        );
      } catch {
        settled.push(false);
      }
    }
    return {schema_version: QUOTA_SETTLEMENT_BATCH_STATUS_RESULT_SCHEMA, settled};
  });
}

export async function readQuotaSettlement(value: unknown): Promise<JsonObject> {
  if (jsonObject(value)?.schema_version === QUOTA_SETTLEMENT_BATCH_STATUS_REQUEST_SCHEMA) {
    return await readQuotaSettlementBatchStatus(value);
  }
  if (jsonObject(value)?.schema_version === "loopx_quota_history_qualification_request_v0") {
    const input = jsonObject(value)!, runs = input.runs, observedAt = input.observed_at;
    if (!Array.isArray(runs) || (observedAt != null && typeof observedAt !== "string")) {
      throw new EffectRuntimeRequestError("history qualification requires Run facts and an optional observation clock");
    }
    return qualifySettlementHistory(runs, typeof observedAt === "string" ? observedAt : null);
  }
  if (jsonObject(value)?.schema_version === RECEIPT_BOUND_WAIT_REQUEST_SCHEMA) {
    return projectReceiptBoundWait(value);
  }
  if (jsonObject(value)?.schema_version === BLOCKED_WAIT_REQUEST_SCHEMA) {
    return prepareBlockedWait(value);
  }
  const request = decodeRequest(value);
  const input = requireJsonObject(value, "quota settlement readback request");
  const spendPrecheck = input.spend_precheck;
  if (spendPrecheck !== undefined && typeof spendPrecheck !== "boolean") {
    throw new EffectRuntimeRequestError("spend_precheck must be a boolean");
  }
  const spendRequest = input.spend_request === undefined ? null
    : requireJsonObject(input.spend_request, "spend_request");
  if (spendRequest !== null && (!spendPrecheck ||
      !Number.isSafeInteger(spendRequest.slots) || typeof spendRequest.source !== "string")) {
    throw new EffectRuntimeRequestError("spend_request requires spend_precheck, integer slots and a source");
  }
  if (spendPrecheck) request.include_record_bodies = true;
  const withOwner = request.borrow_source_admission
    ? withBorrowedQuotaAccountingOwner
    : withQuotaAccountingOwner;
  return await withOwner(
    request.owner,
    async (indexLockHeld) => {
      const matchedSpend: MatchedSpendRecords = {run: null, receipt: null};
      const result = readQuotaSettlementFromRequest(request,
        await readQuotaSettlementSnapshot(
          request.runtime_root,
          request.goal_id,
          undefined,
          request.tolerate_malformed_history,
        ), {matchedSpend});
      const identity = jsonObject(jsonObject(jsonObject(result.identity)?.result)?.value);
      const receipt = spendReceiptTerms(matchedSpend.receipt);
      // Only exact readback opens its matched debit artifact. Check its
      // identity even when the receipt is missing or omits billing terms.
      // Snapshot readers for history and guard discovery use the bounded index.
      const retained = matchedSpend.run !== null
        ? await readQuotaSpendEventFromRun(join(request.runtime_root, "goals", request.goal_id, "runs"),
          matchedSpend.run, request.goal_id)
        : null;
      const ledger = {slots: retained?.slots ?? undefined, source: retained?.source ?? undefined};
      // A delayed Turn confirmation must be at least as strict about durable
      // artifacts as the immediate lost-reply probe. Historical index-only
      // projections do not opt into this proof and keep their existing rules.
      if (input.confirm_spend_ref !== undefined) {
        // Delivery binds the original identity and its writeback. Recheck
        // both under this lock before an existing debit can settle the Turn.
        if (jsonObject(jsonObject(result.delivery)?.result)?.failure !== null) {
          throw new EffectRuntimeRequestError("original writeback is unconfirmed", "malformed_settlement_state");
        }
        const ref = input.confirm_spend_ref;
        const run = matchedSpend.run;
        const metadata = jsonObject(run?.quota_spend_commit);
        if (typeof ref !== "string" || !ref || run?.effect_ref !== ref || metadata?.effect_id !== ref
            || typeof metadata.request_digest !== "string" || ledger.slots !== ORIGINAL_TURN_SPEND_SLOTS) {
          throw new EffectRuntimeRequestError("original debit is unconfirmed", "malformed_settlement_state");
        }
        const verified = await verifyCommittedQuotaAccountingArtifactTransaction({
          kind: "spend", runsDir: join(request.runtime_root, "goals", request.goal_id, "runs"),
          goalRef: quotaGoalRef(request.owner) ?? undefined, indexLockHeld, effectId: ref,
          requestDigest: metadata.request_digest,
        });
        if (verified.status !== "committed") {
          throw new EffectRuntimeRequestError(verified.reason, "malformed_settlement_state");
        }
      }
      let conflict = spendTermsConflict(ledger, receipt);
      if (retained === null && matchedSpend.run !== null && matchedSpend.receipt !== null) {
        // An index row identifies the original debit, but does not provide its
        // terms. Check explicit receipt terms against the matching admission.
        const source = matchedSpend.admissionSource ?? undefined;
        conflict = admissionSpendConflict(source, receipt) ?? (source === undefined && receipt.source !== undefined
          ? "the original Turn admission has no verifiable billing source for the quota spend receipt"
          : null);
      }
      if (conflict !== null && spendRequest === null) {
        throw new EffectRuntimeRequestError(conflict, "malformed_settlement_state");
      }
      if (identity && request.refresh_retry &&
          jsonObject(result.refresh_recovery)?.decision !== "reject" &&
          isTurnScopedSettlementOutcome(request.refresh_retry.delivery_outcome,
            request.refresh_retry.progress_observation, optionalString(identity.todo_id)) &&
          request.refresh_retry.delivery_outcome === "outcome_gap" &&
          await hasMonitorPollTransaction(request.runtime_root, identity as unknown as SettlementIdentity, request.owner)) {
        throw new EffectRuntimeRequestError(
          "a stored Monitor poll may already have committed its observation; recover the exact monitor-poll before an unavailable closeout",
        );
      }
      if (!spendPrecheck || result.found !== true) return result;
      // Preview still needs a fresh full read. The earlier replay check needs
      // only its receipts and whether a spend Run already needs receipt repair.
      const settlement = requireJsonObject(result.settlement, "quota settlement bundle");
      const outcome = requireJsonObject(settlement.result, "quota settlement result");
      const rejection = conflict === null
        ? spendRequest && identity ? originalSpendRejection(result, spendRequest, ledger, receipt) : null
        : rejectedSpend(conflict);
      return {
        schema_version: result.schema_version,
        found: true,
        identity: result.identity,
        settlement: {...settlement, result: {...outcome, value: null}},
        progress: result.progress,
        spend_run_present: matchedSpend.run !== null,
        ...(rejection === null ? {} : {spend_request_rejection: bundle(rejection)}),
      };
    },
  );
}

function spendReceiptTerms(event: JsonObject | null): SpendTerms {
  const {slots, source} = event === null ? {} : details(event);
  // Older rollout envelopes and repaired receipts can omit billing terms.
  return {
    slots: slots == null || slots === "" ? undefined : slots,
    source: source == null || source === "" ? undefined : source,
  };
}

function admissionSpendConflict(source: unknown, receipt: SpendTerms): string | null {
  return spendTermsConflict(
    {slots: ORIGINAL_TURN_SPEND_SLOTS, source: source ?? undefined}, receipt, "the original Turn admission",
  );
}

function spendTermsConflict(
  recorded: SpendTerms,
  receipt: SpendTerms,
  description = "the recorded debit",
): string | null {
  for (const field of ["slots", "source"] as const) {
    if (recorded[field] !== undefined && receipt[field] !== undefined && recorded[field] !== receipt[field]) {
      return `${description} and quota spend receipt disagree on ${field}`;
    }
  }
  return null;
}

function rejectedSpend(reason: string): SettlementResult<JsonObject> {
  return settlementFailed({kind: "quota_spend_rejected", step_kind: "quota_spend", reason});
}

function originalSpendRejection(
  readback: JsonObject, proposed: JsonObject,
  ledger: SpendTerms, receipt: SpendTerms,
): SettlementResult<JsonObject> | null {
  const progress = requireJsonObject(readback.progress, "quota settlement progress");
  if (progress.checkpoint_recovery_required === true && progress.state !== "settled") {
    return rejectedSpend("the original blocked writeback requires replan qualification; run checkpoint-context for this same Turn");
  }
  const guard = jsonObject(readback.heartbeat_receipt);
  const authorizedSource = guard ? details(guard).quota_spend_source : null;
  // Older ledgers can have a rollout receipt but no readable artifact. Keep
  // their receipt facts available and never repair an already mismatched debit.
  const spendEvent = jsonObject(readback.spend_event);
  const spendRun = jsonObject(readback.spend_run);
  const recordedSlots = ledger.slots ?? receipt.slots;
  const recordedSource = ledger.source ?? receipt.source;
  const fallbackSource = recordedSource === "heartbeat" || recordedSource === "visible-goal"
    ? recordedSource : progress.quota_spend_source;
  const source = authorizedSource ?? fallbackSource;
  // Every admitted CLI settlement plan authorizes one slot and the original
  // source. The same check gates initial spend, receipt repair, and replay.
  if (proposed.slots !== ORIGINAL_TURN_SPEND_SLOTS || proposed.source !== source) {
    return rejectedSpend(`original Turn settlement requires --slots ${ORIGINAL_TURN_SPEND_SLOTS} --source ${String(source)}`);
  }
  const slotsConflict = recordedSlots !== undefined && recordedSlots !== proposed.slots;
  const sourceConflict = recordedSource !== undefined && recordedSource !== source;
  // Historical complete receipts may lack the amount projection. A partial
  // debit needs the original charge facts before we can certify its receipt.
  const unverifiableRepair = spendRun !== null && spendEvent === null &&
    (recordedSlots === undefined || recordedSource === undefined);
  return slotsConflict || sourceConflict || unverifiableRepair ? rejectedSpend(unverifiableRepair
      ? "the recorded debit has no verifiable billing terms for receipt repair"
      : "the recorded debit differs from the original Turn settlement plan") : null;
}
