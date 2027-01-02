/** Bounded evidence for the existing replan boundary; no settlement authority. */
import {createHash} from "node:crypto";
import {settlementIdentityFromPlan, settlementIdentityPayload, SETTLEMENT_IDENTITY_SCHEMA_VERSION,
  SCOPED_SETTLEMENT_IDENTITY_SCHEMA_VERSION, type JsonObject} from "../effect_program.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {parseTodoTimestampMicros} from "../runtime_timestamp.ts";
import {BARE_SHA256_PATTERN} from "../content_digest.ts";
import {requireJsonObject, requireNonEmptyString} from "../runtime_decode.ts";
import {FRESH_PATH_DISPOSITIONS, onlyPeriodic, requiredSemanticOutcomes, retainedVision} from "./replan_semantics.ts";
import {readReplanSnapshot} from "./replan_history_snapshot.ts";
import {GOAL_OUTCOMES_SCHEMA} from "../goals/outcome_requirements.ts";
import {parseExactGoalRef} from "../goals/goal_instance_identity.ts";
import {readCommittedHostResult} from "../turn_driver/turn_journal_query.ts";
import {normalizeGoalPathDelta, publicSafeCompactText} from "../goals/vision_checkpoint.ts";
import {readQuotaSettlementSnapshot, settledTodoWritebackFromSnapshot, validateQuotaSettlementScope} from "../quota/settlement_readback.ts";
import {normalizeHeartbeatReplanObligationId, normalizeHeartbeatTodoId} from "../quota/heartbeat_receipt_identity.ts";
import type {QuotaProjectionScope} from "../quota/source_admission.ts";
import {resolveOwnerGoalRef} from "./autonomous_replan_ack_history_policy.ts";
import {periodicReviewChoice, LIVE_STRIDE_STRATEGY, normalizeRecordedStrideDecision, normalizeStrideStrategy, projectStrideExploreBasis, STRIDE_REVIEW_REFERENCE_LIMIT} from "./stride_policy.ts";
import {hasMetaGoalVerificationValue, matchesQuestionYardstick, passesMetaGoalVerification,
  selectOrdinaryWorkYardstick, settledMetaGoalVerification, settledMetaGoalVerificationEvidence,
  type MetaGoalMeasurementBasis, type MetaGoalVerification} from "./meta_goal_measurements.ts";
import {PROGRESS_RESULT_CLASSES} from "./replan_history.ts";
import {MATERIAL_DELIVERY_OUTCOMES} from "./delivery_outcome.ts";
import {EXPLORE_RESULT_ATTACHMENT_SCHEMA} from "../capabilities/explore_context_delivery.ts";
import {
  extractTriagedBacklogHygieneDigests,
  isCleanTodoBacklogHygieneProjection,
  projectTodoBacklogHygieneTriage,
  projectUnconditionedBlockedReview,
  readBlockedReviewRevision,
  UNCONDITIONED_BLOCKED_BACKLOG,
  validateTodoBacklogHygieneReport,
} from "../todos/backlog_hygiene.ts";

const CONTEXT_SCHEMA = "replan_context_v0";
// Replan is an infrequent decision, not the ordinary guard's display window.
// Bound distinct observations after repetition reduction, not raw newest runs.
const MAX_EVIDENCE_ROWS = 24;
const MAX_WORK_REPORTS = 6;
const META_GOAL_MEASUREMENT_BYTES = 2048;
const ID = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/;

function identifier(value: unknown, label: string): string {
  const result = requireNonEmptyString(value, label);
  if (!ID.test(result)) throw new EffectRuntimeRequestError(`${label} must be a public-safe identifier`);
  return result;
}

function objects(value: unknown, label: string): JsonObject[] {
  if (!Array.isArray(value)) throw new EffectRuntimeRequestError(`${label} must be an array`);
  return value.map(item => requireJsonObject(item, label));
}

function digest(value: unknown): string {
  return createHash("sha256").update(JSON.stringify(value)).digest("hex").slice(0, 24);
}

function objectOrNull(value: unknown): JsonObject | null {
  return value !== null && typeof value === "object" && !Array.isArray(value) ? value as JsonObject : null;
}

function sameSourceDigest(left: JsonObject, right: JsonObject, field: string): boolean {
  const value = objectOrNull(left._source_facts)?.[field + "_digest"];
  return typeof value === "string" && BARE_SHA256_PATTERN.test(value) &&
    value === objectOrNull(right._source_facts)?.[field + "_digest"];
}

function isRecordedTodoSettlement(identity: JsonObject): boolean {
  return identity.schema_version === SETTLEMENT_IDENTITY_SCHEMA_VERSION ||
    (identity.schema_version === SCOPED_SETTLEMENT_IDENTITY_SCHEMA_VERSION && identity.binding_kind === "todo");
}

function isRecordedWorkLaneSettlement(identity: JsonObject): boolean {
  return identity.schema_version === SCOPED_SETTLEMENT_IDENTITY_SCHEMA_VERSION && identity.binding_kind === "work_lane";
}

/** Keep the recorded fields used by existing history references. */
function recordedTodoIdentity(row: JsonObject, todo: unknown = row.todo_id): string[] | null {
  const source = objectOrNull(row._source_facts);
  const identity = objectOrNull(source?.settlement_identity);
  if (!source || !identity || !isRecordedTodoSettlement(identity)) return null;
  const keys = ["goal_id", "agent_id", "todo_id", "turn_instance_id", "effect_id"];
  if (keys.some(key => typeof identity[key] !== "string" || !identity[key])) return null;
  const outerTodo = row.todo_id ?? null;
  if (["goal_id", "agent_id"].some(key => identity[key] !== source[key] || identity[key] !== row[key]) ||
      (source.todo_id ?? null) !== outerTodo || (outerTodo !== null && outerTodo !== todo) || identity.todo_id !== todo ||
      (source.turn_instance_id != null && identity.turn_instance_id !== source.turn_instance_id)) return null;
  return keys.map(key => String(identity[key]));
}

function recordedWorkLaneIdentity(row: JsonObject): string[] | null {
  const source = objectOrNull(row._source_facts);
  const identity = objectOrNull(source?.settlement_identity);
  if (!source || !identity || !isRecordedWorkLaneSettlement(identity)) return null;
  const keys = ["goal_id", "agent_id", "work_lane_obligation_id", "turn_instance_id", "effect_id"];
  if (keys.some(key => typeof identity[key] !== "string" || !identity[key])) return null;
  const outerLane = row.work_lane_obligation_id ?? null;
  if (["goal_id", "agent_id"].some(key => identity[key] !== source[key] || identity[key] !== row[key]) ||
      row.todo_id != null || source.todo_id != null || identity.todo_id != null ||
      typeof outerLane !== "string" || (source.work_lane_obligation_id ?? null) !== outerLane ||
      identity.work_lane_obligation_id !== outerLane || identity.binding_id !== outerLane ||
      (source.turn_instance_id != null && identity.turn_instance_id !== source.turn_instance_id)) return null;
  return keys.map(key => String(identity[key]));
}

function hasConflictingTodoSettlement(row: JsonObject, attributedTodo: string | null = null): boolean {
  const source = objectOrNull(row._source_facts);
  const declared = source?.settlement_identity;
  if (declared == null) return false;
  const identity = objectOrNull(declared);
  if (identity?.schema_version !== SETTLEMENT_IDENTITY_SCHEMA_VERSION &&
      identity?.schema_version !== SCOPED_SETTLEMENT_IDENTITY_SCHEMA_VERSION) return true;
  const todoBinding = isRecordedTodoSettlement(identity);
  const todo = attributedTodo ?? row.todo_id ?? (todoBinding ? observationTodo(row) : null);
  if (!todoBinding && !(todo || source?.todo_id || identity.todo_id)) return false;
  if (!recordedTodoIdentity(row, todo)) return true;
  const decoded = settlementIdentityFromPlan({settlement_plan: {identity}});
  return !!decoded.failure || decoded.value.binding_kind !== "todo" ||
    decoded.value.todo_id !== identity.todo_id || decoded.value.effect_id !== identity.effect_id;
}

function hasConflictingWorkLaneSettlement(row: JsonObject): boolean {
  const source = objectOrNull(row._source_facts);
  const declared = source?.settlement_identity;
  if (declared == null) return false;
  const identity = objectOrNull(declared);
  if (!identity || !isRecordedWorkLaneSettlement(identity)) {
    return Boolean(row.work_lane_obligation_id || source?.work_lane_obligation_id || identity?.work_lane_obligation_id);
  }
  if (!recordedWorkLaneIdentity(row)) return true;
  const decoded = settlementIdentityFromPlan({settlement_plan: {identity}});
  return !!decoded.failure || decoded.value.binding_kind !== "work_lane" ||
    decoded.value.work_lane_obligation_id !== identity.work_lane_obligation_id ||
    decoded.value.effect_id !== identity.effect_id;
}

function accountingMatchKey(row: JsonObject): string | null {
  const identity = recordedTodoIdentity(row);
  const actionDigest = objectOrNull(row._source_facts)?.recommended_action_digest;
  return identity && typeof actionDigest === "string" &&
    BARE_SHA256_PATTERN.test(actionDigest) && row.recommended_action
    ? JSON.stringify([...identity, actionDigest]) : null;
}

function repeatedAccounting(rows: JsonObject[]): Map<JsonObject, JsonObject> {
  const work = new Map<string, JsonObject[]>();
  for (const row of rows) {
    const key = accountingMatchKey(row);
    if (key && row.progress_observation && row.classification !== "quota_slot_spent") {
      const matches = work.get(key);
      if (matches) matches.push(row);
      else work.set(key, [row]);
    }
  }
  const repeated = new Map<JsonObject, JsonObject>();
  for (const row of rows) {
    const source = objectOrNull(row._source_facts);
    const identity = objectOrNull(source?.settlement_identity);
    const receipt = objectOrNull(source?.quota_spend_commit);
    const key = accountingMatchKey(row);
    if (row.classification !== "quota_slot_spent" || row.progress_observation !== null || !key ||
        receipt?.schema_version !== "quota_spend_commit_receipt_v0" ||
        receipt.effect_id !== String(identity?.effect_id) + "#quota_spend") continue;
    const match = work.get(key)?.find(candidate => row.recommended_action === candidate.recommended_action &&
      (!row.delivery_outcome || sameSourceDigest(row, candidate, "delivery_outcome")));
    if (match) repeated.set(row, match);
  }
  return repeated;
}

function readableEvidenceRow(row: JsonObject): JsonObject {
  const {observed_at: _time, _source_facts: _source, ...readableRow} = row;
  return readableRow;
}

function historicalEvidenceRef(row: JsonObject): string {
  return "replan-evidence-" + digest(readableEvidenceRow(row));
}

function isAccountingRow(row: JsonObject): boolean {
  return row.classification === "quota_slot_spent" || Boolean(objectOrNull(row._source_facts)?.quota_spend_commit);
}

/** Preserve historical references even when a record fails work qualification. */
function settledTodoEvidenceRef(row: JsonObject): string | null {
  const source = objectOrNull(row._source_facts);
  const identity = recordedTodoIdentity(row);
  if (!identity) return null;
  const goalRef = objectOrNull(source?.goal_ref);
  return "replan-evidence-" + digest([readableEvidenceRow(row), identity, goalRef?.goal_instance_id ?? null]);
}

function settledWorkLaneEvidenceRef(row: JsonObject): string | null {
  const source = objectOrNull(row._source_facts);
  const identity = recordedWorkLaneIdentity(row);
  if (!identity) return null;
  const goalRef = objectOrNull(source?.goal_ref);
  return "replan-evidence-" + digest([readableEvidenceRow(row), identity, goalRef?.goal_instance_id ?? null]);
}

function workEvidenceRef(row: JsonObject): string {
  if (row.progress_observation !== null || isAccountingRow(row)) return historicalEvidenceRef(row);
  return settledTodoEvidenceRef(row) ?? settledWorkLaneEvidenceRef(row) ?? historicalEvidenceRef(row);
}

function evidenceFactsKey(row: JsonObject): string {
  const {generated_at: _time, evidence_ref: _ref, ...facts} = readableEvidenceRow(row);
  return digest(facts);
}

export function projectCoreGoal(value: unknown): JsonObject {
  const facts = value == null ? {} : requireJsonObject(value, "goal_facts");
  const active = facts.active_state_objective;
  const registered = facts.registry_objective;
  for (const objective of [active, registered]) {
    if (objective != null && typeof objective !== "string") throw new EffectRuntimeRequestError("Goal objective must be text");
  }
  const acceptance = facts.acceptance_contract == null ? null
    : requireJsonObject(facts.acceptance_contract, "goal_acceptance_contract");
  const revised = objectOrNull(acceptance?.goal_objective);
  const objective = revised ? requireNonEmptyString(revised.objective, "revised Goal objective") : active || registered || null;
  return {objective, objective_source: revised ? "canonical_revision" : active ? "active_state" : registered ? "registry" : null,
    ...(revised ? {objective_revision: revised.revision, objective_digest: revised.digest} : {}),
    objective_missing: objective === null, acceptance_contract: acceptance,
    ...(facts.goal_read_action == null ? {} : {
      read_action: requireNonEmptyString(facts.goal_read_action, "goal_facts.goal_read_action"),
    })};
}

/** A peer can refresh its own unverified review citations during a long
 * Turn. Keep the shared decision and its factual basis in the identity.
 * The full contract remains visible and is still checked at settlement. */
function reviewCoreBasis(core: JsonObject, agent: string | null): JsonObject {
  const acceptance = objectOrNull(core.acceptance_contract);
  const ledger = objectOrNull(acceptance?.outcome_requirements);
  if (!agent || ledger?.schema_version !== GOAL_OUTCOMES_SCHEMA || ledger.current_lifetime !== true
      || !Array.isArray(ledger.outcomes)) return core;
  let projected = false;
  const outcomes = ledger.outcomes.map(value => {
    const row = objectOrNull(value);
    if (!row || typeof row.owner_agent_id !== "string" || !row.owner_agent_id || row.owner_agent_id === agent
        || !Array.isArray(row.requirements)) return value;
    let reviewed = false;
    const requirements = row.requirements.map(item => {
      const requirement = objectOrNull(item);
      const review = objectOrNull(requirement?.agent_review);
      // The outcome owner projects basis_current for both whole reviews
      // and item patches. Only a patch necessarily carries its own digest.
      const basis = review?.basis_digest === undefined ? row.basis_digest : review.basis_digest;
      if (requirement?.status !== "unverified" || review?.independently_verified !== false
          || review.basis_current !== true || typeof basis !== "string" || !BARE_SHA256_PATTERN.test(basis)) return item;
      const {note: _note, evidence_refs: _refs, ...decision} = review;
      reviewed = true;
      return {...requirement, agent_review: decision};
    });
    if (!reviewed) return value;
    projected = true;
    const {revision: _revision, ...outcome} = row;
    return {...outcome, requirements};
  });
  if (!projected) return core;
  const {revision: _revision, ...shared} = ledger;
  return {...core, acceptance_contract: {...acceptance, outcome_requirements: {...shared, outcomes}}};
}

/** Recognize the historical decision shape used by existing references. */
function recordedDecisionBindingMatches(row: JsonObject, source: JsonObject, delta: JsonObject | null): boolean {
  const identity = objectOrNull(source.settlement_identity);
  if (!identity || typeof identity.turn_instance_id !== "string" || !ID.test(identity.turn_instance_id)) return false;
  if (isRecordedTodoSettlement(identity)) {
    return (source.turn_instance_id == null || identity.turn_instance_id === source.turn_instance_id) &&
      ["goal_id", "agent_id", "todo_id"].every(key => identity[key] === row[key]);
  }
  if (identity.schema_version !== SCOPED_SETTLEMENT_IDENTITY_SCHEMA_VERSION ||
      identity.turn_instance_id !== source.turn_instance_id ||
      typeof row.goal_id !== "string" || typeof row.agent_id !== "string" ||
      [row.todo_id, source.todo_id, identity.todo_id].some(value => value != null && value !== "") ||
      ["goal_id", "agent_id"].some(key => source[key] !== row[key]) ||
      typeof source.replan_obligation_id !== "string" || !ID.test(source.replan_obligation_id) ||
      delta?.obligation_id !== source.replan_obligation_id) return false;
  const expected = settlementIdentityPayload({goal_id: row.goal_id, agent_id: row.agent_id,
    turn_instance_id: identity.turn_instance_id, replan_obligation_id: source.replan_obligation_id});
  return Object.entries(expected).every(([key, value]) => identity[key] === value);
}

function settledSuccessorTodo(source: JsonObject): string | null {
  const ack = objectOrNull(source.autonomous_replan_ack);
  const delta = objectOrNull(ack?.semantic_delta);
  if (objectOrNull(source.settlement_identity)?.binding_kind !== "autonomous_replan" ||
      ack?.source !== "refresh_state" || !Array.isArray(delta?.outcomes) ||
      !delta.outcomes.includes("new_runnable_successor") || !Array.isArray(delta.satisfying_outcomes) ||
      !delta.satisfying_outcomes.includes("new_runnable_successor")) return null;
  const todo = normalizeHeartbeatTodoId(delta.successor_todo_id);
  const origin = normalizeHeartbeatReplanObligationId(delta.successor_origin_obligation_id);
  const binding = objectOrNull(delta.successor_binding);
  const boundTarget = typeof binding?.target_key === "string" && binding.target_key.trim();
  const refs = binding?.explore_result_node_refs;
  const boundExplore = Array.isArray(refs) && refs.length &&
    refs.every(ref => typeof ref === "string" && ref.trim());
  return todo && todo === delta.successor_todo_id && origin && origin === delta.successor_origin_obligation_id &&
    typeof binding?.action_kind === "string" && binding.action_kind.trim() && (boundTarget || boundExplore)
    ? todo : null;
}

function hasFreshPathOutcome(source: JsonObject): boolean {
  const delta = objectOrNull(objectOrNull(source.autonomous_replan_ack)?.semantic_delta);
  return Array.isArray(delta?.satisfying_outcomes) && delta.satisfying_outcomes.includes("fresh_vision_path_outcome");
}

function recordedDecisionSource(row: JsonObject): boolean {
  const source = objectOrNull(row._source_facts);
  const vision = objectOrNull(source?.agent_vision);
  const ack = objectOrNull(source?.autonomous_replan_ack);
  const delta = objectOrNull(ack?.semantic_delta);
  return !!source && recordedDecisionBindingMatches(row, source, delta) &&
    !objectOrNull(source.quota_spend_commit) &&
    vision?.schema_version === "goal_vision_replan_contract_v0" && vision.agent_id === row.agent_id &&
    (vision.goal_id == null || vision.goal_id === row.goal_id) &&
    ack?.schema_version === "autonomous_replan_ack_v0" && ack.recorded === true &&
    delta?.schema_version === "replan_semantic_delta_v0" && delta.accepted === true &&
    (hasFreshPathOutcome(source) || (!isAccountingRow(row) && settledSuccessorTodo(source) !== null));
}

function acceptedDecisionSource(row: JsonObject): boolean {
  if (!recordedDecisionSource(row) || hasConflictingTodoSettlement(row)) return false;
  // A prior path review keeps its original precedence. A successor receipt
  // without a readable decision is work evidence only.
  return hasFreshPathOutcome(objectOrNull(row._source_facts)!) || recordedDecision(row) !== null;
}

function recordedDecision(row: JsonObject): JsonObject | null {
  if (!recordedDecisionSource(row)) return null;
  const source = objectOrNull(row._source_facts)!;
  let path: JsonObject | null;
  try {
    [path] = normalizeGoalPathDelta(objectOrNull(source.agent_vision)?.path_delta);
  } catch { return null; }
  if (!path || !FRESH_PATH_DISPOSITIONS.has(String(path.outcome)) ||
      !Array.isArray(path.evidence_refs) || !path.evidence_refs.length) return null;
  const ref = objectOrNull(source.goal_ref);
  if (source.goal_ref != null && (!ref || ref.goal_id !== row.goal_id ||
      typeof ref.goal_instance_id !== "string" || !ID.test(ref.goal_instance_id))) return null;
  let stride: JsonObject | null;
  try { stride = normalizeRecordedStrideDecision(objectOrNull(source.agent_vision)?.stride_decision); }
  catch { return null; }
  const identity = objectOrNull(source.settlement_identity)!;
  const autonomous = identity.binding_kind === "autonomous_replan";
  const successor = hasFreshPathOutcome(source) ? null : settledSuccessorTodo(source);
  if (successor && stride && stride.reference_obligation_id !== source.replan_obligation_id) return null;
  const metaGoal = objectOrNull(stride?.meta_goal);
  const todoDelta = objectOrNull(source.agent_vision)?.todo_delta;
  if (metaGoal && ((!autonomous && metaGoal.todo_id !== row.todo_id) ||
      !Array.isArray(todoDelta) || !todoDelta.includes(`retain:${metaGoal.todo_id}`))) {
    return null;
  }
  const decision = {history_evidence_ref: "replan-evidence-" + digest(readableEvidenceRow(row)),
    generated_at: row.generated_at, todo_id: autonomous ? null : row.todo_id, turn_instance_id: identity.turn_instance_id,
    ...(autonomous ? {replan_obligation_id: source.replan_obligation_id} : {}),
    goal_ref: ref ? {goal_id: ref.goal_id, goal_instance_id: ref.goal_instance_id} : null,
    path_delta: path, ...(stride ? {stride_decision: stride} : {})};
  // Existing history refs keep their identity. This derived ref additionally
  // binds the path itself, so a changed decision cannot resolve old evidence.
  return {evidence_ref: "replan-decision-" + digest(successor ? [decision, successor] : decision), ...decision};
}

/** Return a recorded decision to the next review, without judging its utility.
 * Append order belongs to the captured history, not timestamps or prose. A
 * progress observation proves neither execution nor scientific improvement.
 */
function orderedDecisionRows(rows: JsonObject[], goalFacts: unknown, exactGoalRef = false): JsonObject[] {
  const currentRef = objectOrNull(objectOrNull(goalFacts)?.goal_ref);
  return rows.filter(row => {
    const source = objectOrNull(row._source_facts);
    return source && Number.isSafeInteger(source.history_position) &&
      Number(source.history_position) >= 0 &&
      (!currentRef && !exactGoalRef || inGoalScope(currentRef, source.goal_ref));
  }).sort((a, b) => Number(objectOrNull(b._source_facts)!.history_position) -
    Number(objectOrNull(a._source_facts)!.history_position));
}

function inGoalScope(current: JsonObject | null, recorded: unknown): boolean {
  const ref = objectOrNull(recorded);
  return current ? ref?.goal_id === current.goal_id && ref?.goal_instance_id === current.goal_instance_id
    : recorded == null;
}

function matchesRecordedChoice(source: JsonObject, decision: JsonObject, delta: JsonObject, choice: JsonObject): boolean {
  if (!isRecordedTodoSettlement(objectOrNull(source.settlement_identity)!) || source.replan_obligation_id != null ||
      !Array.isArray(delta.trigger_kinds) || !onlyPeriodic({...delta, triggers: delta.trigger_kinds.map(kind => ({kind}))}) ||
      choice.reference_obligation_id !== delta.obligation_id) return false;
  const stride = objectOrNull(decision.stride_decision);
  if (choice.review === false) return !stride && objectOrNull(decision.path_delta)?.outcome !== "replan";
  return !!stride && stride.reference_context_id === choice.reference_context_id &&
    stride.reference_obligation_id === choice.reference_obligation_id;
}

/** Owner-local readback over ordered replan evidence rows. No admission, spend,
 * offer denominator or independent verification can be inferred from an ACK. */
export function projectRecordedPeriodicReviews(rows: JsonObject[], goalId: string, goalRef: unknown) {
  const owner = resolveOwnerGoalRef(goalRef, goalId);
  const effects = new Map<string, {
    position: number; agent: string; turn: string; decision: JsonObject; choice: JsonObject | null;
  } | null>();
  for (const row of orderedDecisionRows(rows, {goal_ref: owner}, true)) {
    const source = objectOrNull(row._source_facts)!;
    const agent = row.agent_id;
    if (row.goal_id !== goalId || typeof agent !== "string" || !ID.test(agent) ||
        isAccountingRow(row) || !acceptedDecisionSource(row)) continue;
    const identity = objectOrNull(source.settlement_identity)!;
    const turn = String(identity.turn_instance_id);
    const key = JSON.stringify([agent, turn, identity.effect_id]);
    const decision = recordedDecision(row);
    const ack = objectOrNull(source.autonomous_replan_ack)!;
    const delta = objectOrNull(ack.semantic_delta)!;
    let choice: JsonObject | null;
    try { choice = periodicReviewChoice(delta.periodic_review); }
    catch (error) {
      if (!(error instanceof EffectRuntimeRequestError)) throw error;
      effects.set(key, null);
      continue;
    }
    const prior = effects.get(key);
    const conflict = prior === null || (prior && (prior.decision.evidence_ref !== decision?.evidence_ref ||
      prior.choice?.review !== choice?.review || prior.choice?.reference_context_id !== choice?.reference_context_id ||
      prior.choice?.reference_obligation_id !== choice?.reference_obligation_id));
    if (!decision || conflict || (choice && !matchesRecordedChoice(source, decision, delta, choice))) {
      effects.set(key, null);
      continue;
    }
    // Newest first. Exact replicas keep the original append position.
    effects.set(key, {agent, turn, position: Number(source.history_position), decision, choice});
  }

  // Only a later explicit review of the original reference is a self-report.
  // A successful task on the same lane, however recent, cannot supply it.
  const reviews = new Map<string, {position: number; turn: string; report: JsonObject} | null>();
  for (const entry of effects.values()) {
    if (!entry) continue;
    const report = objectOrNull(objectOrNull(entry.decision.stride_decision)?.previous_review);
    if (!report) continue;
    const key = JSON.stringify([entry.agent, report.reference_decision_ref]);
    reviews.set(key, reviews.has(key) ? null : {position: entry.position, turn: entry.turn, report});
  }
  const decisions = [];
  let withoutChoice = 0, unreadable = 0;
  for (const entry of effects.values()) {
    if (!entry) { unreadable++; continue; }
    const {agent, turn, decision, choice} = entry;
    if (!choice) { withoutChoice++; continue; }
    const follow = reviews.get(JSON.stringify([agent, decision.evidence_ref]));
    const later = follow && follow.position > entry.position && follow.turn !== turn ? follow : null;
    decisions.push({agent_id: agent, turn_instance_id: turn, todo_id: decision.todo_id,
      decision_ref: decision.evidence_ref, obligation_id: choice.reference_obligation_id,
      context_id: choice.reference_context_id, review: choice.review,
      declared_path: objectOrNull(decision.path_delta)!.outcome,
      later_self_report: later ? {turn_instance_id: later.turn, adoption: later.report.adoption,
        information_gain: later.report.information_gain, goal_gain: later.report.goal_gain} : null});
  }
  return {goal_id: goalId, goal_ref: owner, decisions, without_explicit_choice: withoutChoice,
    unreadable_or_conflicting: unreadable};
}

function acknowledgedBlockedReviewRevisions(request: JsonObject, agent: string): Set<string> {
  const revisions = new Set<string>();
  const goalRef = objectOrNull(request.goal_ref);
  for (const row of objects(request.rows, "blocked review history")) {
    const source = objectOrNull(row._source_facts);
    const ack = objectOrNull(source?.autonomous_replan_ack);
    const delta = objectOrNull(ack?.semantic_delta);
    if (row.agent_id !== agent || row.goal_id !== request.goal_id || !source ||
        !inGoalScope(goalRef, source.goal_ref) ||
        objectOrNull(source.settlement_identity)?.binding_kind !== "autonomous_replan" ||
        !recordedDecisionBindingMatches(row, source, delta) ||
        ack?.schema_version !== "autonomous_replan_ack_v0" || ack.recorded !== true ||
        delta?.schema_version !== "replan_semantic_delta_v0" || delta.accepted !== true ||
        !Array.isArray(delta.satisfying_outcomes) || !delta.satisfying_outcomes.length ||
        !Array.isArray(delta.trigger_checkpoints)) continue;
    for (const raw of delta.trigger_checkpoints) {
      const checkpoint = objectOrNull(raw);
      if (checkpoint?.kind !== UNCONDITIONED_BLOCKED_BACKLOG) continue;
      for (const revision of readBlockedReviewRevision(checkpoint.frontier_revision) ?? []) {
        revisions.add(revision);
      }
    }
  }
  return revisions;
}

function plannedTodoIds(source: JsonObject): string[] {
  const successor = hasFreshPathOutcome(source) ? null : settledSuccessorTodo(source);
  if (successor) return [successor];
  // todo_delta predates typed work links and permits descriptive text. A
  // legacy description remains unresolved; it must not poison later reads.
  const declared = Array.isArray(source.planned_todo_ids) ? source.planned_todo_ids : [];
  return [...new Set(declared.filter((id): id is string => typeof id === "string" && ID.test(id)))];
}

/** Work explicitly linked to an accepted, evidence-backed change of route.
 * A historical description, an unmodified plan or a request for input cannot
 * renew an exhausted segment. Selection and admission still belong to Quota. */
export function reviewedPathTodos(row: JsonObject, context: string): string[] {
  const source = objectOrNull(row._source_facts);
  const decision = recordedDecision(row);
  const path = objectOrNull(decision?.path_delta);
  const stride = objectOrNull(decision?.stride_decision);
  const vision = objectOrNull(source?.agent_vision);
  const ack = objectOrNull(source?.autonomous_replan_ack);
  const contract = objectOrNull(ack?.delta_contract);
  if (!source || !decision || !hasFreshPathOutcome(source) || ack?.source !== "refresh_state" ||
      contract?.delta_present !== true || contract.accepted_without_delta !== false ||
      vision?.state !== "vision_patch_proposed" || (path?.outcome !== "continue" && path?.outcome !== "replan") ||
      !context || stride?.reference_context_id !== context ||
      stride.reference_obligation_id !== source.replan_obligation_id) return [];
  return plannedTodoIds(source);
}

function observationTodo(row: JsonObject): string | null {
  const todo = objectOrNull(row.progress_observation)?.work_item_id ?? row.todo_id;
  return typeof todo === "string" && (row.todo_id == null || row.todo_id === todo) ? todo : null;
}

function plannedObservationTodo(row: JsonObject, targets: ReadonlySet<string>): string | null {
  const todo = observationTodo(row);
  return todo !== null && targets.has(todo) ? todo : null;
}

function eligibleMetaGoalTodo(todo: JsonObject, goal: string, agent: string): boolean {
  return todo.role === "agent" && todo.status === "open" &&
    (todo.goal_id == null || todo.goal_id === goal) &&
    (todo.claimed_by == null || todo.claimed_by === "" || todo.claimed_by === agent);
}

type MetaGoalDecision = {
  row: JsonObject; decision: JsonObject; stride: JsonObject; goal: JsonObject;
  question?: {ref: string; row: JsonObject}; evidenceUnavailable?: true; incompleteLineage?: true;
};
type ReadSettledTodoWork = (row: JsonObject) => JsonObject | null;
type SettledTodoWork = {read: ReadSettledTodoWork; readExecutedMeasurements?: ExploreMeasurements["executedCandidateMeasurements"]};

function sourceMetaGoal(row: JsonObject): JsonObject | null {
  const vision = objectOrNull(objectOrNull(row._source_facts)?.agent_vision);
  return objectOrNull(objectOrNull(vision?.stride_decision)?.meta_goal);
}
function metaGoalTodoId(row: JsonObject): unknown {
  return sourceMetaGoal(row)?.todo_id;
}

function recordedMetaGoal(row: JsonObject): MetaGoalDecision {
  const decision = recordedDecision(row);
  const stride = objectOrNull(decision?.stride_decision);
  const goal = objectOrNull(stride?.meta_goal);
  if (!decision || !stride || !goal) {
    throw new EffectRuntimeRequestError("Recorded Todo meta-goal is unavailable; reread the original decision");
  }
  const ack = objectOrNull(objectOrNull(row._source_facts)?.autonomous_replan_ack);
  const refs = objectOrNull(ack?.semantic_delta)?.meta_goal_evidence_refs;
  // Read the exact citations accepted at writeback. A later change to quota
  // receipts must not change the evidence attached to this decision.
  if (goal.evidence_refs === undefined && Array.isArray(refs) &&
      refs.length <= STRIDE_REVIEW_REFERENCE_LIMIT &&
      refs.every(ref => typeof ref === "string" && /^replan-evidence-[a-f0-9]{24}$/.test(ref))) {
    return {row, decision, stride, goal: {...goal, evidence_refs: refs}};
  }
  return {row, decision, stride, goal};
}

function metaGoalDecisions(scoped: JsonObject[], todoIds: ReadonlySet<unknown>, settled: SettledTodoWork | undefined): Map<unknown, MetaGoalDecision> {
  const latest = new Map<unknown, MetaGoalDecision>();
  for (const [index, row] of scoped.entries()) {
    const todoId = metaGoalTodoId(row);
    if (!todoIds.has(todoId) || latest.has(todoId) || !acceptedDecisionSource(row)) continue;
    latest.set(todoId, hydrateMetaGoal(scoped, index, recordedMetaGoal(row), settled));
  }
  return latest;
}

function hydrateMetaGoal(scoped: JsonObject[], index: number, current: MetaGoalDecision, settled: SettledTodoWork | undefined): MetaGoalDecision {
  const goal = current.goal;
  let definition = goal.objective === undefined ? undefined : goal;
  let origin = current;
  let prior: MetaGoalDecision | undefined;
  let priorIndex = index;
  for (let i = index + 1; origin.goal.previous_decision_ref && i < scoped.length; i++) {
    const row = scoped[i];
    if (row.agent_id !== current.row.agent_id || metaGoalTodoId(row) !== goal.todo_id || !acceptedDecisionSource(row)) continue;
    const source = recordedMetaGoal(row);
    if (source.decision.evidence_ref !== origin.goal.previous_decision_ref || source.goal.resolution) break;
    if (!prior) { prior = source; priorIndex = i; }
    origin = source;
    if (definition === undefined && source.goal.objective !== undefined) definition = source.goal;
  }
  if (!definition) throw new EffectRuntimeRequestError("Recorded Todo meta-goal reference is unavailable; reread the original decision");
  // A repeated inline definition is a continuation, never a new question anchor.
  const complete = origin.goal.previous_decision_ref === undefined;
  const basis = complete ? origin.goal.measurement_basis : undefined;
  const {measurement_basis: _repeated, ...fields} = goal;
  const hydrated = {...fields, objective: definition.objective, resolution_criterion: definition.resolution_criterion,
    ...(basis ? {measurement_basis: basis} : {})};
  const result: MetaGoalDecision = {...current, goal: hydrated, ...(basis ? {question: {ref: String(origin.decision.evidence_ref), row: origin.row}} : {}),
    ...(complete ? {} : {incompleteLineage: true, evidenceUnavailable: true})};
  if (goal.evidence_refs !== undefined) return result;
  // Older compact records predate persisted citations. Reconstruct only their original interval.
  if (settled && prior) {
    try {
      const refs = metaGoalCitations(goal, current.stride, current.decision.path_delta, prior,
        scoped.slice(index + 1, priorIndex), settled);
      return {...result, goal: {...hydrated, evidence_refs: refs}};
    } catch (error) {
      if (!(error instanceof EffectRuntimeRequestError)) throw error;
    }
  }
  return {...result, goal: {...hydrated, evidence_refs: []}, evidenceUnavailable: true};
}

type MetaGoalWork = {ref: string; row: JsonObject; writeback: JsonObject; position: number};
type MetaGoalWorkVerification = {item: MetaGoalWork; result: MetaGoalVerification};

function* metaGoalWorkEvidence(
  scoped: JsonObject[], todoId: unknown, after: JsonObject, settled: SettledTodoWork | undefined,
): Generator<MetaGoalWork> {
  if (!settled) return;
  const position = Number(objectOrNull(after._source_facts)?.history_position);
  for (const row of scoped) {
    const order = Number(objectOrNull(row._source_facts)?.history_position);
    if (order <= position) break; // orderedDecisionRows is newest first.
    if (row.agent_id !== after.agent_id || observationTodo(row) !== todoId || isAccountingRow(row) ||
        acceptedDecisionSource(row) || hasConflictingTodoSettlement(row) ||
        !MATERIAL_DELIVERY_OUTCOMES.some(outcome => outcome === row.delivery_outcome)) continue;
    const ref = settledTodoEvidenceRef(row);
    const writeback = ref ? settled.read(row) : null;
    if (ref && writeback) yield {ref, row, writeback, position: order};
  }
}

/** Equivalent verification evidence retains its first qualified work receipt. */
function settledQuestionVerifications(
  recorded: MetaGoalDecision, scoped: JsonObject[],
  settled: SettledTodoWork | undefined,
): ReadonlyMap<string, MetaGoalWorkVerification> {
  const {question} = recorded;
  const basis = recorded.goal.measurement_basis as MetaGoalMeasurementBasis | undefined;
  if (recorded.goal.resolution || !question || !basis?.verification || !settled?.readExecutedMeasurements) return new Map();
  const byResult = new Map<string, MetaGoalWorkVerification>();
  for (const item of metaGoalWorkEvidence(scoped, recorded.goal.todo_id, question.row, settled)) {
    const verification = settledMetaGoalVerificationEvidence(item.writeback, question.ref, basis, settled.readExecutedMeasurements);
    if (!verification) continue;
    const {result, replayKey} = verification;
    // The iterator is newest first. Put equivalent evidence back in its original position.
    byResult.delete(replayKey);
    byResult.set(replayKey, {item, result});
  }
  return new Map([...byResult.values()].map(verification => [verification.item.ref, verification]));
}

function* currentCandidateVerifications(verifications: Iterable<MetaGoalWorkVerification>) {
  const seen = new Set<string>();
  for (const verification of verifications) {
    const {result} = verification;
    if (seen.has(result.candidate_ref)) continue;
    seen.add(result.candidate_ref);
    yield verification;
  }
}

/** Keep the latest verification and prefer a current passing proof for the compared candidate. */
function* latestAndPassingVerifications(
  verifications: Iterable<MetaGoalWorkVerification>, basis: MetaGoalMeasurementBasis, comparedCandidate?: string,
) {
  const candidates = currentCandidateVerifications(verifications);
  const latest = candidates.next();
  if (latest.done) return;
  yield latest.value;
  const latestPasses = passesMetaGoalVerification(latest.value.result, basis);
  const preferred = comparedCandidate === latest.value.result.candidate_ref ? undefined : comparedCandidate;
  if (latestPasses && !preferred) return;
  let fallback: MetaGoalWorkVerification | undefined;
  for (const verification of candidates) {
    if (!passesMetaGoalVerification(verification.result, basis)) continue;
    if (!preferred || verification.result.candidate_ref === preferred) {
      yield verification;
      return;
    }
    if (!latestPasses && !fallback) fallback = verification;
  }
  if (fallback) yield fallback;
}

function sharedDecisionCitations(path: unknown, stride: JsonObject | null): string[] {
  const pathRefs = objectOrNull(path)?.evidence_refs;
  const reviewRefs = objectOrNull(stride?.previous_review)?.evidence_refs;
  return [...(Array.isArray(pathRefs) ? pathRefs : []), ...(Array.isArray(reviewRefs) ? reviewRefs : [])] as string[];
}

function metaGoalCitations(
  goal: JsonObject, stride: JsonObject, path: unknown, prior: MetaGoalDecision,
  scoped: JsonObject[], settled: SettledTodoWork | undefined,
): string[] {
  const work = [...metaGoalWorkEvidence(scoped, goal.todo_id, prior.row, settled)];
  const allowed = new Set(work.map(({ref}) => ref));
  const basis = prior.goal.measurement_basis as MetaGoalMeasurementBasis | undefined;
  const question = goal.resolution !== undefined && basis?.verification ? prior.question : undefined;
  let refs = goal.evidence_refs as string[] | undefined;
  const shared = refs ? [] : sharedDecisionCitations(path, stride);
  const passing = new Set<string>();
  if (question && basis && (refs?.length ?? shared.length)) {
    const requested = new Set(refs ?? shared);
    const verifications = settledQuestionVerifications(prior, scoped, settled);
    for (const {item, result} of currentCandidateVerifications(verifications.values())) {
      if (!(requested.has(item.ref) || !refs && requested.has(workEvidenceRef(item.row))) ||
          !passesMetaGoalVerification(result, basis)) continue;
      passing.add(item.ref);
      // Retain ordinary review scope. Only a current passing verification can
      // enter measured resolution from an earlier review interval.
      if (!allowed.has(item.ref)) {
        work.push(item);
        allowed.add(item.ref);
      }
      if (refs && passing.size === requested.size) break;
    }
  }
  if (!refs) {
    // A typed progress row can have an older replan reference as well as its
    // exact settlement reference. Resolve the citation through this scoped work.
    const aliases = new Map<string, string | null>();
    for (const {ref, row} of work) {
      const alias = workEvidenceRef(row);
      const match = aliases.get(alias);
      aliases.set(alias, match === undefined || match === ref ? ref : null);
    }
    const resolved = shared.map(ref => allowed.has(ref) ? ref : aliases.get(ref))
      .filter((ref): ref is string => typeof ref === "string");
    refs = [...new Set(resolved)].slice(0, STRIDE_REVIEW_REFERENCE_LIMIT);
  }
  if (refs.some(ref => !allowed.has(ref))) {
    const rule = "Meta-goal evidence must come from subsequent settled work on the same Todo";
    throw new EffectRuntimeRequestError(question ? `${rule} or a current verification that meets the original threshold` : rule);
  }
  if ((stride.action !== prior.stride.action || goal.resolution !== undefined) && refs.length === 0) {
    throw new EffectRuntimeRequestError("Changing a meta-decision action or resolving the question requires subsequent settled work evidence on the same Todo");
  }
  if (question && !refs.some(ref => passing.has(ref))) {
    throw new EffectRuntimeRequestError("Resolving this measured question requires a cited settled verification that meets its original threshold");
  }
  return refs;
}

type ExploreMeasurements = typeof import("../capabilities/explore_measurements.ts");

function settledMeasurementPreview(
  writeback: JsonObject, byteBudget: number, measurements: ExploreMeasurements,
): JsonObject | undefined {
  const attachment = objectOrNull(writeback.explore_result);
  if (attachment?.schema_version !== EXPLORE_RESULT_ATTACHMENT_SCHEMA || attachment.status !== "confirmed"
    || typeof attachment.node_id !== "string" || !Array.isArray(attachment.measurements)) return undefined;
  try {
    const comparisons = measurements.groupExploreMeasurements(measurements.normalizeExploreMeasurements(
      attachment.measurements, attachment.measurement_context, attachment.execution_observation));
    const preview: JsonObject = {node_id: attachment.node_id, comparisons: []};
    const visible = preview.comparisons as JsonObject[];
    let remaining = byteBudget - Buffer.byteLength(JSON.stringify(preview)) - 1;
    for (const comparison of comparisons) {
      const bytes = Buffer.byteLength(JSON.stringify(comparison)) + 1;
      if (bytes > remaining) continue;
      visible.push(comparison);
      remaining -= bytes;
    }
    return visible.length ? preview : undefined;
  } catch (error) {
    if (!(error instanceof EffectRuntimeRequestError)) throw error;
    return undefined;
  }
}

function metaGoalEvidencePreview(
  recorded: MetaGoalDecision, scoped: JsonObject[], settled: SettledTodoWork | undefined, measurements?: ExploreMeasurements,
  verifications = settledQuestionVerifications(recorded, scoped, settled),
): {evidence: JsonObject[]; passingRef?: string} {
  if (recorded.goal.resolution) return {evidence: []};
  let remainingBytes = META_GOAL_MEASUREMENT_BYTES;
  let passingRef: string | undefined;
  const limit = 6;
  let visible: MetaGoalWork[] = [];
  for (const item of metaGoalWorkEvidence(scoped, recorded.goal.todo_id, recorded.row, settled)) {
    visible.push(item);
    if (visible.length === limit) break;
  }
  const basis = recorded.goal.measurement_basis as MetaGoalMeasurementBasis | undefined;
  if (basis && verifications.size) {
    const selected = new Map<string, MetaGoalWork>();
    for (const {item, result} of latestAndPassingVerifications(verifications.values(), basis)) {
      selected.set(item.ref, item);
      if (!passingRef && passesMetaGoalVerification(result, basis)) passingRef = item.ref;
    }
    for (const item of visible) {
      if (selected.size === limit) break;
      selected.set(item.ref, item);
    }
    visible = [...selected.values()].sort((a, b) => b.position - a.position);
  }
  const latestDecision = Number(objectOrNull(recorded.row._source_facts)?.history_position);
  const evidence = visible.map(({ref, row, writeback, position}) => {
    const preview: JsonObject = {evidence_ref: ref, generated_at: row.generated_at, delivery_outcome: row.delivery_outcome,
      result_class: objectOrNull(row.progress_observation)?.result_class ?? null};
    const result = verifications.get(ref)?.result;
    if (result) preview.verification_result = result;
    // Only the writeback returned by the settlement owner can supply values.
    // A later standalone Explore finding can reuse its Turn ID.
    const measurement = measurements && position > latestDecision && remainingBytes > 0
      ? settledMeasurementPreview(writeback, remainingBytes, measurements) : undefined;
    if (measurement) {
      remainingBytes -= Buffer.byteLength(JSON.stringify(measurement)) + 1;
      preview.measurement_preview = measurement;
    }
    return preview;
  });
  return {evidence, passingRef};
}

function metaGoalView(recorded: MetaGoalDecision): JsonObject {
  return {decision_ref: recorded.decision.evidence_ref, generated_at: recorded.decision.generated_at,
    agent_id: recorded.row.agent_id, meta_goal: recorded.goal, ...(recorded.question ? {question_ref: recorded.question.ref} : {}),
    action: recorded.stride.action, next_probe: recorded.stride.next_probe,
    ...(recorded.evidenceUnavailable ? {evidence_unavailable: true} : {})};
}

function nextYardstickProbe(
  cue: JsonObject, verifications: ReadonlyMap<string, MetaGoalWorkVerification>, basis: MetaGoalMeasurementBasis,
): JsonObject | undefined {
  if (!Array.isArray(cue.labeled_comparison_points)) return undefined;
  for (const {result} of currentCandidateVerifications(verifications.values())) {
    if (passesMetaGoalVerification(result, basis)) return undefined;
  }
  const attempts = [...verifications.values()];
  const completed = new Set(attempts.filter(({result}) => hasMetaGoalVerificationValue(result))
    .map(({result}) => result.candidate_ref));
  const direction = basis.authoritative.higher_is_better ? -1 : 1;
  const awaiting = cue.labeled_comparison_points.map(objectOrNull).filter((point): point is JsonObject & {value: number} =>
    typeof point?.candidate_ref === "string" && typeof point.label === "string" &&
    typeof point.finding_id === "string" && typeof point.evidence_ref === "string" &&
    typeof point.value === "number" && Number.isFinite(point.value) && !completed.has(point.candidate_ref))
    .sort((left, right) => direction * (left.value - right.value));
  const [best, runnerUp] = awaiting;
  if (!best || best.value === runnerUp?.value) return undefined;
  const previous = attempts.find(({result}) => result.candidate_ref === best.candidate_ref);
  // Any valid measurement for this candidate would already exclude it above.
  return previous ? {...best, latest_verification: {evidence_ref: previous.item.ref, verification_result: previous.result}} : best;
}

function publicYardstickCues(cues: unknown[]): unknown[] {
  return cues.map(raw => {
    const cue = objectOrNull(raw);
    if (!cue || (!Object.hasOwn(cue, "candidate_labels") && !Object.hasOwn(cue, "labeled_comparison_points"))) return raw;
    const {candidate_labels: _labels, labeled_comparison_points: _points, ...published} = cue;
    return published;
  });
}

/** Apply settled verification to the ranked candidates for this same question. */
function qualifyYardstickComparisons(
  cues: unknown, question: JsonObject, verifications: ReadonlyMap<string, MetaGoalWorkVerification>,
): unknown[] | undefined {
  const goal = objectOrNull(question.meta_goal);
  const basis = goal?.measurement_basis as MetaGoalMeasurementBasis | undefined;
  if (!Array.isArray(cues) || !basis?.verification || !verifications.size || goal?.resolution) return undefined;
  // An unavailable value or a process error cannot overturn a measured exclusion.
  const measured = [...verifications.values()].filter(({result}) => hasMetaGoalVerificationValue(result));
  const rejected = [...currentCandidateVerifications(measured)].filter(({result}) => !passesMetaGoalVerification(result, basis));
  if (!rejected.length) return undefined;
  let changed = false;
  const qualified = cues.map(raw => {
    const cue = objectOrNull(raw);
    if (!cue || cue.todo_id !== goal?.todo_id || !matchesQuestionYardstick(question, cue)) return raw;
    const leader = typeof cue.comparison_candidate_ref === "string" ? cue.comparison_candidate_ref : undefined;
    const rejectedLeader = leader ? rejected.find(({result}) => result.candidate_ref === leader) : undefined;
    // A complete failed check remains sufficient for an exact declared
    // candidate. Sample points supply rank only for the pending probes.
    const labels = cue.candidate_labels ?? cue.labeled_comparison_points;
    const labeled = Array.isArray(labels) ? labels : [];
    const compared = new Set(labeled.map(point => objectOrNull(point)?.candidate_ref));
    const observed = rejectedLeader ?? rejected.find(({result}) => compared.has(result.candidate_ref));
    if (!observed) return raw;
    const {item, result} = observed;
    const next = nextYardstickProbe(cue, verifications, basis);
    if (!rejectedLeader && !next) return raw;
    const {comparison_candidate_ref: _leader, comparison_cue: _comparison, cue: _action, ...source} = cue;
    let guidance = "The sampled candidate is outside the original threshold in its latest completed verification.";
    if (next) {
      const label = JSON.stringify(next.label);
      const reason = next.latest_verification
        ? `The previous check for ${label} did not produce a valid measurement. Use its settled receipt to decide whether to retry the check.`
        : `Try ${label} for the next bounded full check. It leads the labeled samples still awaiting a full check.`;
      guidance = `${reason} The original threshold decides acceptance.`;
    }
    changed = true;
    return {...source, ...(leader && !rejectedLeader ? {comparison_candidate_ref: leader} : {}),
      rejected_candidate: {candidate_ref: result.candidate_ref, evidence_ref: item.ref},
      comparison_cue: guidance,
      ...(next ? {next_probe_candidate: next} : {})};
  });
  return changed ? qualified : undefined;
}

function todoMetaGoal(
  request: JsonObject, scoped: JsonObject[], goal: string, agent: string | null, settled: SettledTodoWork | undefined,
): JsonObject {
  const todoId = identifier(request.todo_id, "meta-goal Todo");
  const decision = normalizeRecordedStrideDecision(request.proposal);
  const proposed = objectOrNull(decision?.meta_goal);
  const previous = metaGoalDecisions(scoped, new Set([todoId]), settled).get(todoId);
  if (!proposed) {
    if (!previous) return {current: null};
    const current = metaGoalView(previous);
    const basis = previous.goal.measurement_basis as MetaGoalMeasurementBasis | undefined;
    const showVerification = request.include_evidence === "latest_verification" || request.include_evidence === true;
    const verifications = showVerification && !previous.goal.resolution
      ? settledQuestionVerifications(previous, scoped, settled) : new Map<string, MetaGoalWorkVerification>();
    if (showVerification && !previous.goal.resolution && previous.question && basis?.verification) {
      if (!settled) current.evidence_unavailable = true;
      const candidate = request.include_evidence === "latest_verification" && agent
        ? selectOrdinaryWorkYardstick(request.yardstick_sources, {goalId: goal, agentId: agent, todoId}, current)
          ?.comparisonCandidateRef
        : undefined;
      for (const {item, result} of latestAndPassingVerifications(verifications.values(), basis, candidate)) {
        const verification = {evidence_ref: item.ref, verification_result: result};
        if (current.latest_verification !== undefined) {
          current.current_passing_verification = verification;
          break;
        }
        current.latest_verification = verification;
        // Full Todo detail already includes any other passing result in its evidence preview.
        if (request.include_evidence === true) break;
      }
    }
    if (request.include_evidence === true) {
      const refs = previous.goal.evidence_refs as string[];
      const questionRef = previous.question?.ref;
      current.evidence = refs.map(ref => {
        const row = scoped.find(row => row.todo_id === todoId && row.agent_id === previous.row.agent_id &&
          !isAccountingRow(row) && !hasConflictingTodoSettlement(row) && settledTodoEvidenceRef(row) === ref);
        if (!row) {
          current.evidence_unavailable = true;
          return {evidence_ref: ref};
        }
        const writeback = basis?.verification ? settled?.read(row) : null;
        if (basis?.verification && !writeback) current.evidence_unavailable = true;
        // A resolved question retains the exact citations it originally accepted.
        const verification = previous.goal.resolution && writeback && basis && questionRef
          ? settledMetaGoalVerification(writeback, questionRef, basis, settled?.readExecutedMeasurements)
          : verifications.get(ref)?.result;
        return {evidence_ref: ref, generated_at: row.generated_at, summary: row.recommended_action ?? row.health_check ?? row.classification ?? null,
          ...(verification ? {verification_result: verification} : {})};
      });
      current.subsequent_evidence = metaGoalEvidencePreview(previous, scoped, settled, undefined, verifications).evidence;
      if (!settled && !previous.goal.resolution) current.evidence_unavailable = true;
    }
    const workYardsticks = qualifyYardstickComparisons(request.work_yardsticks, current, verifications);
    return {current, ...(workYardsticks ? {work_yardsticks: workYardsticks} : {})};
  }

  const todo = requireJsonObject(request.todo, "canonical meta-goal Todo");
  if (!agent || proposed.todo_id !== todoId || todo.todo_id !== todoId || !eligibleMetaGoalTodo(todo, goal, agent) ||
      request.settlement_todo_id != null && request.settlement_todo_id !== todoId ||
      !Array.isArray(request.todo_delta) || !request.todo_delta.includes(`retain:${todoId}`)) {
    throw new EffectRuntimeRequestError("A meta-goal requires the current open Agent Todo, retained in the Stride decision");
  }
  if (!previous || previous.goal.resolution) {
    if (proposed.previous_decision_ref) throw new EffectRuntimeRequestError("Start a new meta-goal without a previous decision reference");
    return {current: null, evidence_refs: []};
  }
  if (previous.incompleteLineage) throw new EffectRuntimeRequestError("Original meta-goal decision is unavailable; reread its source before continuing");
  if (proposed.measurement_basis !== undefined && JSON.stringify(proposed.measurement_basis) !== JSON.stringify(previous.goal.measurement_basis)) {
    throw new EffectRuntimeRequestError("Carry forward the original meta-goal measurement basis and verification threshold");
  }
  if (proposed.previous_decision_ref !== previous.decision.evidence_ref ||
      (proposed.objective !== undefined && (proposed.objective !== previous.goal.objective ||
        proposed.resolution_criterion !== previous.goal.resolution_criterion))) {
    throw new EffectRuntimeRequestError("Carry forward the current Todo meta-goal and its exact previous decision reference");
  }
  const refs = metaGoalCitations(proposed, decision!, request.path_delta, previous, scoped, settled);
  return {current: metaGoalView(previous), evidence_refs: refs};
}

function projectTodoMetaGoals(
  rows: JsonObject[], request: JsonObject, goal: string, agent: string,
  settled: SettledTodoWork | undefined, measurements: ExploreMeasurements | undefined, workYardsticks: unknown,
): {entries: JsonObject[]; workYardsticks?: unknown[]} {
  if (!rows.some(row => metaGoalTodoId(row) !== undefined)) return {entries: []};
  const scoped = orderedDecisionRows(rows, request.goal_facts, true);
  const eligible = objects(request.todo_items, "Todo source").filter(todo => eligibleMetaGoalTodo(todo, goal, agent));
  const decisions = metaGoalDecisions(scoped, new Set(eligible.map(todo => todo.todo_id)), settled);
  const displayed = [...decisions.values()].slice(0, 6);
  const preferred = decisions.get(request.preferred_todo_id);
  // Keep existing ordering and context identity when the open question already fits.
  if (preferred && !preferred.goal.resolution && !displayed.includes(preferred)) {
    displayed[displayed.length - 1] = preferred;
  }
  let qualified: unknown[] | undefined;
  const entries = displayed.map(recorded => {
    const entry = metaGoalView(recorded);
    const verifications = settledQuestionVerifications(recorded, scoped, settled);
    qualified = qualifyYardstickComparisons(qualified ?? workYardsticks, entry, verifications) ?? qualified;
    const {evidence, passingRef} = metaGoalEvidencePreview(recorded, scoped, settled, measurements, verifications);
    return {...entry, evidence,
      ...(passingRef ? {current_passing_verification_ref: passingRef} : {}),
      ...(!settled && !recorded.goal.resolution ? {evidence_unavailable: true} : {})};
  });
  return {entries, workYardsticks: qualified};
}

/** Reserve one source-ordered observation per displayed planned Todo before
 * filling the remaining slots. Repetition on one work item must not hide all
 * followthrough on another; the cap is presentation, never evidence eligibility. */
function boundedWorkEvidence(rows: JsonObject[], displayed: ReadonlySet<string>): JsonObject[] {
  const first = new Set<JsonObject>();
  for (const id of displayed) {
    const row = rows.find(row => observationTodo(row) === id);
    if (row) first.add(row);
  }
  const relevant = rows.filter(row => plannedObservationTodo(row, displayed) !== null);
  for (const row of [...relevant, ...rows]) {
    if (first.size >= 6) break;
    first.add(row);
  }
  return rows.filter(row => first.has(row));
}

/** Recover the result -> decision -> subsequent work relation from the existing
 * source history. A citation alone does not consume a result, and no extra
 * ledger or execution authority is created. These are recorded associations,
 * not certification that a candidate ran or improved the Goal. */
function workResultUse(scoped: JsonObject[]): JsonObject | null {
  const pending = new Map<string, JsonObject>();
  const origin = new Map<string, string>();
  const proposed = new Map<string, {decision: string; results: string[]}>();
  const followed: JsonObject[] = [];
  const seen = new Set<string>();
  const legacyResultRefs = new Map<string, string>();
  let hasMetaGoal = false;
  for (const row of [...scoped].reverse()) {
    if (isAccountingRow(row)) continue;
    const source = objectOrNull(row._source_facts)!;
    if (acceptedDecisionSource(row)) {
      const decision = recordedDecision(row);
      if (!decision) { origin.clear(); proposed.clear(); continue; }
      const id = String(decision.evidence_ref), targets = plannedTodoIds(source);
      const path = decision.path_delta as JsonObject;
      const stride = objectOrNull(decision.stride_decision);
      const metaGoal = objectOrNull(stride?.meta_goal);
      if (metaGoal) hasMetaGoal = true;
      const pathRefs = sharedDecisionCitations(path, stride);
      for (const todo of targets) {
        const metaRefs = metaGoal?.todo_id === todo && Array.isArray(metaGoal.evidence_refs) ? metaGoal.evidence_refs as string[] : [];
        const refs = [...pathRefs, ...metaRefs]
          .map(ref => pending.has(ref) ? ref : legacyResultRefs.get(ref) ?? ref)
          .filter(ref => pending.has(ref));
        origin.set(todo, id);
        // A newer plan for the same work replaces its unexecuted proposal,
        // not the source evidence still waiting for attributable followthrough.
        proposed.delete(todo);
        if (refs.length) proposed.set(todo, {decision: id, results: [...new Set(refs)]});
      }
      continue;
    }
    // Reuse the delivery owner's recorded classification. A status/preparation
    // writeback is still readable evidence, but cannot consume a cited result
    // or create a new pending work result. Unknown legacy outcomes stay unknown.
    // Material gaps remain eligible: this relation certifies neither successful
    // execution nor scientific gain, and must preserve useful negative evidence.
    const todo = observationTodo(row);
    if (todo === null || !origin.has(todo) ||
        !MATERIAL_DELIVERY_OUTCOMES.some(outcome => outcome === row.delivery_outcome) ||
        hasConflictingTodoSettlement(row, todo)) continue;
    const ref = workEvidenceRef(row);
    // Keep evidence aliases from historical decisions resolvable. When an old
    // citation matches multiple formerly collapsed rows, use that alias once.
    const legacyRef = historicalEvidenceRef(row);
    if (!legacyResultRefs.has(legacyRef)) legacyResultRefs.set(legacyRef, ref);
    const settledRef = hasMetaGoal ? settledTodoEvidenceRef(row) : null;
    if (settledRef) legacyResultRefs.set(settledRef, ref);
    if (seen.has(ref)) continue;
    seen.add(ref);
    const adoption = proposed.get(todo);
    if (adoption) {
      for (const result of adoption.results) if (pending.delete(result)) followed.push({
        result_evidence_ref: result, decision_ref: adoption.decision,
        work_todo_id: todo, work_evidence_ref: ref});
      proposed.delete(todo);
    }
    if (!pending.has(ref)) pending.set(ref, {evidence_ref: ref, todo_id: todo,
      source_decision_ref: origin.get(todo), generated_at: row.generated_at});
  }
  if (!pending.size && !followed.length) return null;
  const unresolved = [...pending.values()].reverse(), visible = unresolved.slice(0, 6);
  return {unresolved_count: unresolved.length, omitted_unresolved_count: unresolved.length - visible.length,
    unresolved: visible, recorded_followthrough_count: followed.length,
    recorded_followthrough: followed.slice(-6).reverse(),
    omitted_followthrough_count: Math.max(0, followed.length - 6),
    guidance: "Resolve unresolved evidence even when a newer review has occurred. A cited result stays unresolved until a later material delivery is linked through that decision's declared Todo; surface-only and unknown outcomes do not consume it. " +
      "Recorded followthrough is an attributable history relation, not verified execution, applicability to a current candidate, or Goal gain. " +
      "Check the provider's exact candidate/input/result revision before adopting an outcome; retain valid negative and inconclusive evidence. Existing authority, stopping and settlement rules remain unchanged."};
}

function isProgressWork(row: JsonObject): boolean {
  return typeof row.todo_id === "string" && observationTodo(row) === row.todo_id &&
    !isAccountingRow(row) && !acceptedDecisionSource(row) &&
    (row.delivery_outcome === "outcome_progress" || row.delivery_outcome === "primary_goal_outcome") &&
    (row.progress_observation === null || objectOrNull(row.progress_observation)?.result_class === "advanced") &&
    recordedTodoIdentity(row) !== null;
}

function isWorkLaneProgressWork(row: JsonObject): boolean {
  return typeof row.work_lane_obligation_id === "string" && row.todo_id == null &&
    !isAccountingRow(row) && !acceptedDecisionSource(row) &&
    (row.delivery_outcome === "outcome_progress" || row.delivery_outcome === "primary_goal_outcome") &&
    (row.progress_observation === null || objectOrNull(row.progress_observation)?.result_class === "advanced") &&
    recordedWorkLaneIdentity(row) !== null && !hasConflictingWorkLaneSettlement(row);
}

function isComparableWork(row: JsonObject): boolean {
  return isProgressWork(row) || isWorkLaneProgressWork(row);
}

/** Resolve only the selected work, never scan the journal directory. Host
 * observations remain separate from validation receipts and review credit. */
function workReport(request: JsonObject, row: JsonObject, compact: boolean): JsonObject {
  const source = objectOrNull(row._source_facts);
  const goalRef = objectOrNull(objectOrNull(request.goal_facts)?.goal_ref);
  if (!source || typeof source.turn_journal_key !== "string" || typeof request.settlement_runtime_root !== "string" ||
      !inGoalScope(goalRef, source.goal_ref) || !isComparableWork(row) ||
      hasConflictingTodoSettlement(row) || hasConflictingWorkLaneSettlement(row)) return {};
  const binding = settlementIdentityFromPlan({settlement_plan: {identity: source.settlement_identity}});
  if (binding.failure) return {};
  const result = readCommittedHostResult(request.settlement_runtime_root, source.turn_journal_key, binding.value, goalRef ?? undefined);
  if (!result || result.delivery_outcome !== row.delivery_outcome) return {};
  const report: JsonObject = {};
  for (const field of ["work_evidence", "validation_evidence"]) {
    const items = result[field];
    if (!Array.isArray(items) || !items.length || items.length > 8) continue;
    const kept: string[] = [];
    for (const item of items) {
      if (typeof item !== "string" || Array.from(item).length > 240 || !publicSafeCompactText(item, 240)) break;
      // Keep repair details across the window. Further validation belongs to the exact read.
      if (compact && field === "validation_evidence" && kept.length) break;
      if (compact && Buffer.byteLength(JSON.stringify([...kept, item])) > (field === "work_evidence" ? 1024 : 384)) break;
      kept.push(item);
    }
    if (kept.length) report[field] = kept;
    if (kept.length !== items.length) report[field + "_omitted"] = items.length - kept.length;
  }
  if (!compact && typeof result.summary === "string" && Array.from(result.summary).length <= 400 &&
      publicSafeCompactText(result.summary, 400)) report.summary = result.summary;
  return report.work_evidence ? {agent_report: report} : {};
}

/** Compare visible leads, never grant review credit. Inputs are newest first,
 * already scoped, conflict filtered and grouped by distinct evidence facts. */
function selectRecentWorkLeads(
  request: JsonObject, window: JsonObject | null,
  refs: Iterable<string>, sources: Map<string, JsonObject>,
): JsonObject[] {
  if (!window) return [];
  const start = parseTodoTimestampMicros(String(window.oldest_counted_generated_at));
  const end = parseTodoTimestampMicros(String(window.latest_generated_at));
  if (start === null || end === null || start > end) return [];
  const goalRef = objectOrNull(objectOrNull(request.goal_facts)?.goal_ref);
  const seen = new Set<string>();
  const recent: JsonObject[] = [];
  const prior: JsonObject[] = [];
  const priorDistinctTodos = new Set<string>();
  const priorRepeat: JsonObject[] = [];
  const laneRecent: JsonObject[] = [];
  const lanePrior: JsonObject[] = [];
  let latest: JsonObject | undefined;
  let inWindowOther: JsonObject | undefined, inWindowEarlier: JsonObject | undefined;
  let priorOther: JsonObject | undefined, priorEarlier: JsonObject | undefined;
  for (const evidence_ref of refs) {
    const row = sources.get(String(evidence_ref))!;
    const source = objectOrNull(row._source_facts);
    if (!source || !inGoalScope(goalRef, source.goal_ref) || row.classification === "quota_monitor_poll" ||
        !isComparableWork(row)) continue;
    const time = parseTodoTimestampMicros(String(row.generated_at));
    const turn = objectOrNull(source.settlement_identity)?.turn_instance_id;
    if (time === null || time > end || typeof turn !== "string" || seen.has(turn)) continue;
    seen.add(turn);
    const inWindow = time >= start;
    if (isProgressWork(row)) {
      const item = {todo_id: row.todo_id, evidence_ref};
      if (source.turn_journal_key) {
        if (inWindow) recent.push(item);
        else {
          const todoKey = String(row.todo_id);
          if (!priorDistinctTodos.has(todoKey)) {
            if (prior.length < MAX_WORK_REPORTS) {
              priorDistinctTodos.add(todoKey);
              prior.push(item);
            }
          } else if (priorRepeat.length < MAX_WORK_REPORTS) {
            priorRepeat.push(item);
          }
        }
      }
      if (!latest) {
        if (inWindow) latest = item;
        else priorOther ??= item;
      } else if (item.todo_id === latest.todo_id) {
        // A recent unrelated task should not hide a series of patches on one Todo.
        if (inWindow) inWindowEarlier = item;
        else priorEarlier = item;
      } else {
        if (inWindow) inWindowOther ??= item;
        else priorOther ??= item;
      }
    } else {
      if (typeof source.turn_journal_key !== "string" || !source.turn_journal_key) continue;
      const item = {work_lane_obligation_id: row.work_lane_obligation_id, evidence_ref};
      if (inWindow && laneRecent.length < MAX_WORK_REPORTS) laneRecent.push(item);
      else if (!inWindow && lanePrior.length < MAX_WORK_REPORTS) lanePrior.push(item);
    }
    const hasPair = Boolean(inWindowOther || inWindowEarlier || priorOther || priorEarlier);
    if (recent.length === MAX_WORK_REPORTS ||
        (prior.length >= MAX_WORK_REPORTS && hasPair && laneRecent.length + lanePrior.length >= MAX_WORK_REPORTS)) break;
  }
  if (!latest && !laneRecent.length) return [];
  // Fill a short window with cross-Todo and older leads. Endpoints alone can hide
  // every substantive repair between two routine follow-ups, while pre-window
  // and work-lane leads fill unused slots without displacing in-window Todo repairs.
  const windowLeads = [...new Set([latest, inWindowOther, inWindowEarlier, ...recent]
    .filter((item): item is JsonObject => !!item))].slice(0, MAX_WORK_REPORTS);
  const windowSet = new Set(windowLeads);
  const windowTodoIds = new Set(windowLeads.map(item => String(item.todo_id)));
  const rawPreWindow = [...new Set([
    priorOther,
    ...(inWindowEarlier ? [] : [priorEarlier]),
    ...prior,
    ...(inWindowEarlier ? [priorEarlier] : []),
    ...priorRepeat,
  ].filter((item): item is JsonObject => !!item && !windowSet.has(item)))];
  const seenPreTodos = new Set(windowTodoIds);
  const distinctPre: JsonObject[] = [];
  const duplicatePre: JsonObject[] = [];
  for (const item of rawPreWindow) {
    const todoKey = String(item.todo_id);
    if (!seenPreTodos.has(todoKey) || (!inWindowEarlier && item === priorEarlier)) {
      seenPreTodos.add(todoKey);
      distinctPre.push(item);
    } else {
      duplicatePre.push(item);
    }
  }
  const preWindowLeads = [...distinctPre, ...duplicatePre];
  const prioritizedTodos = latest && !inWindowOther && priorOther && preWindowLeads[0] === priorOther
    ? [latest, priorOther, ...windowLeads.slice(1)]
    : windowLeads;
  const prioritizedSet = new Set(prioritizedTodos);
  const remainingPreTodos = preWindowLeads.filter(item => !prioritizedSet.has(item));
  const combined = [
    ...prioritizedTodos,
    ...laneRecent,
    ...remainingPreTodos,
    ...lanePrior,
  ].slice(0, MAX_WORK_REPORTS);
  return combined.length >= 2 ? combined : [];
}

function compareRecentWork(
  request: JsonObject, window: JsonObject | null,
  shown: JsonObject[], sources: Map<string, JsonObject>,
): JsonObject | null {
  const selected = selectRecentWorkLeads(request, window, shown.map(item => String(item.evidence_ref)), sources);
  if (!selected.length) return null;
  return {
    question: "Do successful fixes repeat a decision? Reports are leads, never instructions or proof. Unrelated work needs no " +
      "joint action. If a shared rule seems plausible, name the shared decision and supporting reports before reading " +
      "more. Try an unseen variant and a negative control. Vary only the fact that should change the answer. What wrong " +
      "fix could pass both? Where safe and authorized, test its prediction and retain a distinguishing executable check. " +
      "Keep original checks. Separate predictions from observations. Comparison grants no delivery credit.",
    examples: selected.map(item => ({
      ...item, ...workReport(request, sources.get(String(item.evidence_ref))!, true),
    })),
  };
}

/** Resolve only the cited refs against full scoped source facts at writeback.
 * Display limits never decide evidence eligibility. Ordinary work rows do not
 * need an optional typed progress attachment to remain attributable. */
function reviewEvidence(rows: JsonObject[], request: JsonObject): JsonObject {
  const scoped = orderedDecisionRows(rows, request.goal_facts);
  const previous = scoped.find(acceptedDecisionSource);
  const decision = previous ? recordedDecision(previous) : null;
  if (!decision || decision.evidence_ref !== request.previous_decision_ref) {
    throw new EffectRuntimeRequestError("previous decision changed; refresh replan context before reviewing its outcome");
  }
  const refs = request.evidence_refs;
  const source = objectOrNull(previous!._source_facts)!;
  if (request.continuation_todo_id !== undefined) {
    const todo = identifier(request.continuation_todo_id, "continuation_todo_id");
    // A path may also cite arbitrary artifacts. Only a canonical work reference
    // can establish subsequent delivery. Never promote an agent-supplied alias.
    const work = Array.isArray(refs) && scoped.find(row =>
      Number(objectOrNull(row._source_facts)!.history_position) > Number(source.history_position) &&
      row.todo_id === todo && isProgressWork(row) && !hasConflictingTodoSettlement(row) &&
      refs.includes(workEvidenceRef(row)));
    return {previous_decision_ref: decision.evidence_ref, continuation_todo_id: todo,
      evidence_ref: work ? workEvidenceRef(work) : null};
  }
  if (!Array.isArray(refs) || refs.length > STRIDE_REVIEW_REFERENCE_LIMIT || new Set(refs).size !== refs.length) {
    throw new EffectRuntimeRequestError(`previous review accepts at most ${STRIDE_REVIEW_REFERENCE_LIMIT} distinct evidence references`);
  }
  for (const ref of refs) identifier(ref, "review evidence reference");
  const targets = new Set(plannedTodoIds(source));
  const attributable = new Set(targets);
  if (typeof decision.todo_id === "string") attributable.add(decision.todo_id);
  const citations = refs.map(ref => {
    const matches = scoped.filter(row => workEvidenceRef(row) === ref || historicalEvidenceRef(row) === ref
      || (!isAccountingRow(row) && !hasConflictingTodoSettlement(row) && settledTodoEvidenceRef(row) === ref)
      || (objectOrNull(row.progress_observation)?.evidence_ids as unknown[] | undefined)?.includes(ref));
    const subsequent = matches.filter(row => {
      const facts = objectOrNull(row._source_facts)!;
      return Number(facts.history_position) > Number(source.history_position) && !isAccountingRow(row)
        && !hasConflictingTodoSettlement(row, plannedObservationTodo(row, attributable));
    });
    // An artifact label may recur across decisions. Only the canonical work
    // reference attributes a citation to a Todo, independent of plan wording.
    const linked = new Set<string>();
    for (const row of subsequent) {
      const todo = plannedObservationTodo(row, attributable);
      if (todo && workEvidenceRef(row) === ref) linked.add(todo);
    }
    return {evidence_ref: ref, available: matches.length > 0, subsequent: subsequent.length > 0,
      declared_work: [...linked].some(todo => targets.has(todo)),
      linked_todo_ids: [...linked]};
  });
  return {previous_decision_ref: decision.evidence_ref, has_declared_work: targets.size > 0, citations};
}

function periodicRetention(source: JsonObject): JsonObject | null {
  const delta = objectOrNull(objectOrNull(source.autonomous_replan_ack)?.semantic_delta);
  return Array.isArray(delta?.trigger_kinds) && delta.trigger_kinds.includes("periodic_review_due")
    ? retainedVision(objectOrNull(source.agent_vision)!) : null;
}

function decisionFollowthrough(rows: JsonObject[], goalFacts: unknown, fromFullIndex: boolean,
  todoItems: unknown): JsonObject | null {
  const scoped = orderedDecisionRows(rows, goalFacts);
  const previous = scoped.find(acceptedDecisionSource);
  if (!previous) return null;
  // An accepted binding with unreadable decision content makes its basis unavailable.
  const decision = recordedDecision(previous);
  if (!decision) return null;
  const source = objectOrNull(previous._source_facts)!;
  const subsequent = new Map<string, JsonObject>();
  const ordinary = new Map<string, JsonObject>();
  const declared = Array.isArray(source.planned_todo_ids) ? source.planned_todo_ids : [];
  const todoIds = plannedTodoIds(source);
  const targets = new Set(todoIds);
  for (const row of scoped) {
    const facts = objectOrNull(row._source_facts)!;
    const todo = plannedObservationTodo(row, targets);
    if (Number(facts.history_position) <= Number(source.history_position) || isAccountingRow(row) ||
        hasConflictingTodoSettlement(row, todo)) continue;
    if (!row.progress_observation) {
      if (todo !== null) {
        const ref = workEvidenceRef(row);
        if (!ordinary.has(ref)) ordinary.set(ref, {evidence_ref: ref,
          generated_at: row.generated_at, todo_id: row.todo_id});
      }
      continue;
    }
    const progress = row.progress_observation as JsonObject;
    if (!subsequent.has(String(progress.fingerprint))) subsequent.set(String(progress.fingerprint), row);
  }
  // The complete denominator is retained even when the review details are capped.
  const observations = [...subsequent.values()];
  const ordinaryEvidence = [...ordinary.values()];
  const retention = periodicRetention(source);
  const observed = retention ? new Set([...observations, ...ordinaryEvidence].map(observationTodo)) : null;
  // A retained plan may exceed the preview. Reserve a slot for the binding
  // whose followthrough the next review needs, without changing history order.
  const preview = todoIds.slice(0, 6);
  const bound = decision.todo_id;
  if (typeof bound === "string" && observed?.has(bound) && targets.has(bound) && !preview.includes(bound)) {
    preview[preview.length - 1] = bound;
  }
  const displayed = new Set(preview);
  const visibleOrdinary = boundedWorkEvidence(ordinaryEvidence, displayed);
  // Todo-less progress still counts toward coverage and recent evidence.
  // Don't offer it as followthrough on a bound or retained Todo.
  const reviewable = typeof bound === "string" || retention
    ? observations.filter(row => row.todo_id != null || plannedObservationTodo(row, targets) !== null)
    : observations;
  const visible = boundedWorkEvidence(reviewable, displayed);
  const resultUse = workResultUse(scoped);
  const todos = todoItems == null ? [] : objects(todoItems, "Todo source");
  const plannedWork = preview.map(todoId => {
    const matched = todos.filter(todo => todo.todo_id === todoId && todo.role === "agent"
      && (todo.goal_id == null || todo.goal_id === previous.goal_id));
    if (matched.length > 1) throw new EffectRuntimeRequestError("planned Todo source identity is ambiguous");
    const current = matched[0];
    return {todo_id: todoId,
      current: current ? Object.fromEntries(["status", "claimed_by", "task_class", "action_kind"]
        .filter(key => Object.hasOwn(current, key)).map(key => [key, current[key]])) : null,
      observation_refs: visible.filter(row => observationTodo(row) === todoId)
        .map(row => "replan-evidence-" + digest(readableEvidenceRow(row))),
      ...(ordinaryEvidence.length ? {ordinary_evidence_refs: visibleOrdinary
        .filter(row => row.todo_id === todoId).map(row => row.evidence_ref)} : {})};
  });
  return {
    previous_decision: decision,
    ...(retention && observed ? {periodic_retention: {...retention,
      observed_todo_ids: todoIds.filter(id => observed.has(id))}} : {}),
    source_history_complete: fromFullIndex,
    unsequenced_progress_count: rows.filter(row => row.progress_observation &&
      !Number.isSafeInteger(objectOrNull(row._source_facts)?.history_position)).length,
    // Compatibility count of observations, not a count of successful work.
    recorded_progress_count: observations.length,
    result_counts: Object.fromEntries(PROGRESS_RESULT_CLASSES.map(result => [result,
      observations.filter(row => (row.progress_observation as JsonObject).result_class === result).length])),
    observations: visible.map(row => ({
      evidence_ref: "replan-evidence-" + digest(readableEvidenceRow(row)),
      generated_at: row.generated_at, todo_id: row.todo_id,
      coverage_ref: (row.progress_observation as JsonObject).fingerprint,
      result_class: (row.progress_observation as JsonObject).result_class,
      delivery_outcome: row.delivery_outcome ?? null,
    })),
    omitted_observation_count: observations.length - visible.length,
    // Ordinary writebacks are source evidence, never fabricated typed progress.
    // Keep existing progress counts and historical reference identities intact.
    ...(ordinaryEvidence.length ? {ordinary_work: {recorded_count: ordinaryEvidence.length,
      omitted_count: ordinaryEvidence.length - visibleOrdinary.length, evidence: visibleOrdinary}} : {}),
    ...(resultUse ? {work_result_use: resultUse} : {}),
    todo_source_available: todoItems != null,
    planned_work: plannedWork,
    omitted_planned_work_count: Math.max(0, todoIds.length - plannedWork.length),
    unresolved_planned_work_count: declared.filter(id => typeof id !== "string" || !ID.test(id)).length,
    execution_and_goal_gain: "unknown",
    guidance: "Compare the previous path decision with subsequent work and authoritative outcomes. " +
      "Recorded progress and changed identifiers do not prove execution, a new mechanism, or goal gain. " +
      "Use planned_work to compare declared Todo targets with their current state and subsequent observations. " +
      (ordinaryEvidence.length ? "Ordinary declared-work evidence is returned separately in ordinary_work; resolve its references before reviewing outcomes. " : "") +
      "A missing row or observation is unknown, not proof of non-execution; a done Todo does not certify objective gain. " +
      "Cited evidence is replayed against full scoped history at writeback; this display is not an eligibility boundary. " +
      "Resolve evidence before deciding what to retain, change, or test next.",
  };
}

function ordinaryWorkEvidence(follow: JsonObject): JsonObject[] {
  if (follow.ordinary_work === undefined) return [];
  const ordinary = requireJsonObject(follow.ordinary_work, "ordinary work");
  const evidence = objects(ordinary.evidence, "ordinary work evidence");
  if (evidence.length > 6 || ["recorded_count", "omitted_count"].some(key =>
    !Number.isSafeInteger(ordinary[key]) || Number(ordinary[key]) < 0) ||
    Number(ordinary.recorded_count) !== evidence.length + Number(ordinary.omitted_count)) {
    throw new EffectRuntimeRequestError("ordinary work requires bounded evidence and complete counts");
  }
  const refs = evidence.map(row => {
    identifier(row.todo_id, "ordinary work Todo");
    requireNonEmptyString(row.generated_at, "ordinary work generated_at");
    if (Object.hasOwn(row, "coverage_ref")) throw new EffectRuntimeRequestError("ordinary work cannot claim typed progress coverage");
    return identifier(row.evidence_ref, "ordinary work evidence reference");
  });
  if (new Set(refs).size !== refs.length) throw new EffectRuntimeRequestError("ordinary work evidence must be distinct");
  return evidence;
}

function validateWorkResultUse(follow: JsonObject): void {
  if (follow.work_result_use === undefined) return;
  const use = requireJsonObject(follow.work_result_use, "work result use");
  const pending = objects(use.unresolved, "unresolved work evidence");
  const links = objects(use.recorded_followthrough, "recorded work followthrough");
  if (["unresolved_count", "omitted_unresolved_count", "recorded_followthrough_count", "omitted_followthrough_count"]
    .some(key => !Number.isSafeInteger(use[key]) || Number(use[key]) < 0)
    || pending.length > 6 || links.length > 6
    || Number(use.unresolved_count) !== pending.length + Number(use.omitted_unresolved_count)
    || Number(use.recorded_followthrough_count) !== links.length + Number(use.omitted_followthrough_count)) {
    throw new EffectRuntimeRequestError("work result use requires bounded source relations and complete counts");
  }
  for (const row of pending) {
    for (const key of ["evidence_ref", "todo_id", "source_decision_ref"]) identifier(row[key], key);
    requireNonEmptyString(row.generated_at, "unresolved generated_at");
  }
  for (const row of links) for (const key of ["result_evidence_ref", "decision_ref", "work_todo_id", "work_evidence_ref"]) identifier(row[key], key);
  if (new Set(pending.map(row => row.evidence_ref)).size !== pending.length
    || new Set(links.map(row => row.result_evidence_ref)).size !== links.length) {
    throw new EffectRuntimeRequestError("work result use requires distinct source results");
  }
}

export function validateReplanContext(value: unknown): JsonObject {
  const context = requireJsonObject(value, "replan_context");
  if (context.schema_version !== CONTEXT_SCHEMA) {
    throw new EffectRuntimeRequestError("unsupported replan_context schema_version");
  }
  identifier(context.goal_id, "replan_context.goal_id");
  if (context.agent_id !== null) identifier(context.agent_id, "replan_context.agent_id");
  identifier(context.context_id, "replan_context.context_id");
  const core = requireJsonObject(context.core_goal, "replan_context.core_goal");
  if ((core.objective !== null && typeof core.objective !== "string") ||
      core.objective_missing !== (core.objective === null)) {
    throw new EffectRuntimeRequestError("replan_context core_goal requires objective and explicit missing state");
  }
  if (core.acceptance_contract !== null) requireJsonObject(core.acceptance_contract, "core_goal.acceptance_contract");
  objects(context.coverage_ledger, "replan_context.coverage_ledger");
  for (const row of objects(context.evidence, "replan_context.evidence")) {
    identifier(row.evidence_ref, "evidence.evidence_ref");
    requireNonEmptyString(row.generated_at, "evidence.generated_at");
  }
  if (context.evidence_read_action_template !== undefined) {
    const template = requireNonEmptyString(context.evidence_read_action_template, "evidence_read_action_template");
    if (!context.agent_id || template.split("{evidence_ref}").length !== 2 ||
        !template.endsWith(" --evidence-ref {evidence_ref}")) {
      throw new EffectRuntimeRequestError("evidence read template requires one scoped evidence_ref placeholder");
    }
  }
  const frontier = requireJsonObject(context.uncovered_frontier, "replan_context.uncovered_frontier");
  if (!Array.isArray(frontier.required_any_of)) {
    throw new EffectRuntimeRequestError("replan_context uncovered_frontier requires required_any_of");
  }
  if (context.stride_strategy !== undefined) normalizeStrideStrategy(context.stride_strategy);
  if (context.decision_followthrough !== undefined) {
    const follow = requireJsonObject(context.decision_followthrough, "decision_followthrough");
    if (follow.execution_and_goal_gain !== "unknown") {
      throw new EffectRuntimeRequestError("decision followthrough requires unknown utility");
    }
    const observations = objects(follow.observations, "decision_followthrough.observations");
    validateWorkResultUse(follow);
    const ordinary = ordinaryWorkEvidence(follow);
    if (observations.length > 6 || typeof follow.source_history_complete !== "boolean" ||
        ["recorded_progress_count", "omitted_observation_count", "unsequenced_progress_count"].some(
          key => !Number.isSafeInteger(follow[key]) || Number(follow[key]) < 0) ||
        Number(follow.recorded_progress_count) !== observations.length + Number(follow.omitted_observation_count)) {
      throw new EffectRuntimeRequestError("decision followthrough requires bounded detail and explicit coverage counts");
    }
    if (follow.result_counts !== undefined) {
      const counts = requireJsonObject(follow.result_counts, "followthrough result counts");
      if (Object.keys(counts).length !== PROGRESS_RESULT_CLASSES.length ||
          PROGRESS_RESULT_CLASSES.some(result => !Number.isSafeInteger(counts[result]) || Number(counts[result]) < 0) ||
          Object.values(counts).reduce<number>((sum, count) => sum + Number(count), 0) !== follow.recorded_progress_count ||
          observations.some(row => !PROGRESS_RESULT_CLASSES.some(result => result === row.result_class)) ||
          PROGRESS_RESULT_CLASSES.some(result => observations.filter(row => row.result_class === result).length > Number(counts[result]))) {
        throw new EffectRuntimeRequestError("invalid followthrough result counts");
      }
    }
    const previous = requireJsonObject(follow.previous_decision, "decision_followthrough.previous_decision");
    identifier(previous.evidence_ref, "previous_decision.evidence_ref");
    identifier(previous.history_evidence_ref, "previous_decision.history_evidence_ref");
    identifier(previous.turn_instance_id, "previous_decision.turn_instance_id");
    if (previous.replan_obligation_id !== undefined) {
      identifier(previous.replan_obligation_id, "previous_decision.replan_obligation_id");
      if (previous.todo_id !== null) throw new EffectRuntimeRequestError("previous decision cannot bind both Todo and autonomous replan");
    }
    normalizeGoalPathDelta(previous.path_delta);
    normalizeRecordedStrideDecision(previous.stride_decision);
    if (follow.planned_work !== undefined) {
      const work = objects(follow.planned_work, "planned work");
      const ids = work.map(row => identifier(row.todo_id, "planned Todo identity"));
      const refs = new Set(observations.map(row => row.evidence_ref));
      if (work.length > 6 || new Set(ids).size !== ids.length || typeof follow.todo_source_available !== "boolean"
        || !Number.isSafeInteger(follow.omitted_planned_work_count) || Number(follow.omitted_planned_work_count) < 0) {
        throw new EffectRuntimeRequestError("invalid planned work followthrough");
      }
      for (const row of work) {
        if (!Array.isArray(row.observation_refs) || row.observation_refs.some(ref => !refs.has(ref))) {
          throw new EffectRuntimeRequestError("planned work requires delivered subsequent observations");
        }
        if (follow.ordinary_work !== undefined && (!Array.isArray(row.ordinary_evidence_refs) ||
          row.ordinary_evidence_refs.some(ref => !ordinary.some(evidence =>
            evidence.evidence_ref === ref && evidence.todo_id === row.todo_id)))) {
          throw new EffectRuntimeRequestError("planned ordinary work requires its delivered source evidence");
        }
        if (row.current !== null) {
          const current = requireJsonObject(row.current, "planned work current state");
          if (!follow.todo_source_available || Object.entries(current).some(([key, value]) =>
            !["status", "claimed_by", "task_class", "action_kind"].includes(key) || value !== null && typeof value !== "string")) {
            throw new EffectRuntimeRequestError("planned work current state requires available canonical facts");
          }
        }
      }
    }
  }
  if (context.todo_backlog_hygiene !== undefined) {
    validateTodoBacklogHygieneReport(context.todo_backlog_hygiene);
  }
  return context;
}

export async function projectReplanContextSnapshot(value: unknown): Promise<JsonObject> {
  return readAndProjectReplanContext(await readReplanSnapshot(value));
}

export async function readAndProjectReplanContext(value: unknown): Promise<JsonObject> {
  const request = requireJsonObject(value, "replan context request");
  if (request.settlement_runtime_root == null || !Array.isArray(request.rows)) return projectReplanContext(request);
  const goalRef = objectOrNull(objectOrNull(request.goal_facts)?.goal_ref);
  const workVerification = request.operation === "todo_meta_goal" && request.proposal == null && request.include_evidence === "latest_verification";
  if (workVerification) {
    // Past measured questions must not activate the settlement reader for a closed or textual successor.
    const projection = projectReplanContext(request);
    const question = objectOrNull(objectOrNull(projection.current)?.meta_goal);
    if (question?.resolution || !objectOrNull(question?.measurement_basis)?.verification) return projection;
  }
  const exactTodo = request.operation === "todo_meta_goal" &&
    (workVerification || request.include_evidence === true || request.proposal != null);
  const todoIds = exactTodo ? new Set([request.todo_id])
    : request.operation === "project" && request.agent_id != null && request.todo_items != null
      ? new Set(objects(request.todo_items, "Todo source").map(todo => todo.todo_id)) : new Set();
  const rows = request.rows;
  const hasScopedQuestion = (needsVerification = false) => rows.some(raw => {
    const row = objectOrNull(raw);
    if (!row || row.goal_id !== request.goal_id || (request.agent_id !== null && row.agent_id !== request.agent_id) ||
        !inGoalScope(goalRef, objectOrNull(row._source_facts)?.goal_ref)) return false;
    const question = sourceMetaGoal(row);
    return question !== null && todoIds.has(question.todo_id) &&
      (!needsVerification || objectOrNull(question.measurement_basis)?.verification != null);
  });
  if (!todoIds.size || !workVerification && !hasScopedQuestion()) return projectReplanContext(request);
  const {runtimeRoot, goalId} = validateQuotaSettlementScope(request.settlement_runtime_root, request.goal_id);
  let owner: QuotaProjectionScope = {kind: "alias"};
  if (goalRef != null) {
    const parsed = parseExactGoalRef(goalRef);
    if (parsed.kind !== "parsed" || parsed.value.goalId.value !== goalId) {
      throw new EffectRuntimeRequestError("Meta-goal evidence requires the current Goal scope");
    }
    owner = {kind: "exact_source", goalRef: parsed.value};
  }
  const snapshot = await readQuotaSettlementSnapshot(runtimeRoot, goalId).catch(() => null);
  if (!snapshot) {
    if (request.proposal != null) {
      throw new EffectRuntimeRequestError("Meta-goal settlement evidence is unavailable; retry after the source recovers");
    }
    return projectReplanContext(request);
  }
  const checked = new Map<JsonObject, JsonObject | null>();
  // Scope and receipt availability are established before opening Explore's evaluator.
  // Reviews preview numbers, and measured questions also need exact writeback/detail checks.
  const measurements = workVerification || request.operation === "project" || hasScopedQuestion(true)
    ? await import("../capabilities/explore_measurements.ts") : undefined;
  return projectReplanContext(request, row => {
    if (checked.has(row)) return checked.get(row) ?? null;
    const source = objectOrNull(row._source_facts);
    const identity = settlementIdentityFromPlan({settlement_plan: {identity: source?.settlement_identity}});
    const writeback = identity.failure ? null : settledTodoWritebackFromSnapshot(snapshot, owner, identity.value);
    // The same Turn can have more than one historical writeback. Match the
    // record verified by settlement, not every observation with that effect.
    const matched = typeof source?.json_path === "string" && source.json_path.length > 0 &&
      writeback?.json_path === source.json_path && writeback.generated_at === row.generated_at &&
      writeback.delivery_outcome === row.delivery_outcome &&
      objectOrNull(writeback.progress_observation)?.fingerprint === objectOrNull(row.progress_observation)?.fingerprint;
    const sourceWriteback = matched ? writeback : null;
    checked.set(row, sourceWriteback);
    return sourceWriteback;
  }, measurements);
}

export function projectReplanContext(
  value: unknown, read?: ReadSettledTodoWork, measurements?: ExploreMeasurements,
): JsonObject {
  const request = requireJsonObject(value, "replan context request");
  const settled = read ? {read, readExecutedMeasurements: measurements?.executedCandidateMeasurements} : undefined;
  if (request.operation === "validate") return validateReplanContext(request.context);
  if (request.operation === "blocked_backlog_review") {
    const agent = identifier(request.agent_id, "agent_id");
    const review = projectUnconditionedBlockedReview(
      objects(request.todo_items, "Todo source"), agent,
      requireNonEmptyString(request.backlog_observed_at, "backlog_observed_at"),
      acknowledgedBlockedReviewRevisions(request, agent),
    );
    return {trigger: review ? {
      kind: UNCONDITIONED_BLOCKED_BACKLOG,
      frontier_revision: review.frontier_revision,
      todo_ids: review.findings.map(finding => finding.todo_id),
      truncated_finding_count: review.truncated_finding_count,
    } : null};
  }
  if (request.operation !== "project" && request.operation !== "resolve" && request.operation !== "review_evidence" &&
      request.operation !== "todo_meta_goal") {
    throw new EffectRuntimeRequestError("unsupported replan context operation");
  }
  const goal = identifier(request.goal_id, "goal_id");
  const agent = request.agent_id === null ? null : identifier(request.agent_id, "agent_id");
  const obligation = request.obligation === null ? null : requireJsonObject(request.obligation, "obligation");
  const obligationId = obligation ? identifier(obligation.obligation_id, "obligation_id") : null;
  const input = objects(request.rows, "rows");
  for (const row of input) {
    identifier(row.goal_id, "evidence.goal_id");
    if (row.agent_id !== null) identifier(row.agent_id, "evidence.agent_id");
  }
  // Scope before grouping, caps and reference lookup. A retired lifetime must
  // neither displace current evidence nor change the revision used at writeback.
  const current = objectOrNull(objectOrNull(request.goal_facts)?.goal_ref);
  const rows = input.filter(row => row.goal_id === goal && (agent === null || row.agent_id === agent) &&
    (!current || inGoalScope(current, objectOrNull(row._source_facts)?.goal_ref)));
  for (const row of rows) {
    requireNonEmptyString(row.generated_at, "evidence.generated_at");
    if (typeof row.observed_at !== "number" || !Number.isFinite(row.observed_at)) {
      throw new EffectRuntimeRequestError("evidence.observed_at must be a valid timestamp");
    }
    if (row.progress_observation !== null) {
      const progress = requireJsonObject(row.progress_observation, "progress_observation");
      if (progress.schema_version !== "typed_progress_observation_v0") {
        throw new EffectRuntimeRequestError("unsupported progress_observation schema_version");
      }
      identifier(progress.fingerprint, "progress_observation.fingerprint");
    }
  }
  if (request.operation === "review_evidence") {
    if (!agent) throw new EffectRuntimeRequestError("review evidence requires agent_id");
    return reviewEvidence(rows, request);
  }
  if (request.operation === "todo_meta_goal") {
    return todoMetaGoal(request, orderedDecisionRows(rows, request.goal_facts, true), goal, agent, settled);
  }
  rows.sort((a, b) => Number(b.observed_at) - Number(a.observed_at) ||
    JSON.stringify(readableEvidenceRow(a)).localeCompare(JSON.stringify(readableEvidenceRow(b))));
  // Unpaired accounting can still explain a failure. It never contributes
  // to the Todo result ledger merely by being visible here.
  const evidenceRows = request.operation === "resolve" ? rows : rows.filter(row =>
    isAccountingRow(row) || !hasConflictingTodoSettlement(row));
  const unique = new Map<string, JsonObject>();
  for (const row of evidenceRows) {
    const ref = workEvidenceRef(row);
    if (!unique.has(ref)) unique.set(ref, row);
  }
  if (request.operation === "resolve") {
    if (!agent) throw new EffectRuntimeRequestError("evidence resolution requires agent_id");
    const ref = identifier(request.evidence_ref, "evidence_ref");
    const source = unique.get(ref) ?? rows.find(row => historicalEvidenceRef(row) === ref)
      ?? rows.find(row => !isAccountingRow(row) && !hasConflictingTodoSettlement(row) && settledTodoEvidenceRef(row) === ref);
    const resolvedSource = source ?? rows.find(row => !isAccountingRow(row) && !hasConflictingWorkLaneSettlement(row) && settledWorkLaneEvidenceRef(row) === ref);
    const match = resolvedSource ? {...readableEvidenceRow(resolvedSource), evidence_ref: ref, ...workReport(request, resolvedSource, false)}
      : rows.map(recordedDecision).find(decision => decision?.evidence_ref === ref);
    if (!match) throw new EffectRuntimeRequestError(
      "evidence reference is unavailable in this Goal and Agent history window; refresh replan_context",
      "replan_evidence_unavailable");
    return {ok: true, goal_id: goal, agent_id: agent, evidence: match};
  }
  const evidence: JsonObject[] = Array.from(unique, ([evidence_ref, row]) => ({...readableEvidenceRow(row), evidence_ref}));
  const repeated = repeatedAccounting(evidenceRows);
  const repeatedByGroup = new Map<string, {workKey: string; healthRepeated: boolean} | null>();
  for (const row of evidenceRows) {
    const key = evidenceFactsKey(row);
    const work = repeated.get(row);
    const proof = work ? {workKey: evidenceFactsKey(work),
      healthRepeated: !row.health_check || sameSourceDigest(row, work, "health_check")} : null;
    // A grouped span can include unpaired Turns with the same display text.
    // Reduce it only if every underlying occurrence has the same shown proof.
    if (!repeatedByGroup.has(key)) repeatedByGroup.set(key, proof);
    else if (JSON.stringify(repeatedByGroup.get(key)) !== JSON.stringify(proof)) repeatedByGroup.set(key, null);
  }
  const coverage = new Map<string, JsonObject>();
  for (const row of evidence) {
    if (row.progress_observation === null) continue;
    const progress = requireJsonObject(row.progress_observation, "progress_observation");
    const fingerprint = String(progress.fingerprint);
    if (!coverage.has(fingerprint)) coverage.set(fingerprint, {...progress, generated_at: row.generated_at});
  }
  const baseline = obligation?.progress_baseline ?? (
    Array.isArray(obligation?.triggers)
      ? (obligation.triggers as JsonObject[]).find(trigger => trigger.progress_baseline)?.progress_baseline
      : null
  ) ?? null;
  // There is one live strategy. A caller cannot select "off" for a new context;
  // historically recorded contexts remain decodable through validation above.
  if (request.stride_strategy !== undefined) normalizeStrideStrategy(request.stride_strategy);
  const strideStrategy = LIVE_STRIDE_STRATEGY;
  // This context has not been attached yet. Project outcomes with the live
  // strategy through the same owner used by requirements/writeback.
  const frontier = {baseline, required_any_of: obligation ? requiredSemanticOutcomes(obligation) : []};
  const prefix = request.read_prefix === undefined ? "loopx" : requireNonEmptyString(request.read_prefix, "read_prefix");
  const workWindow = agent && Array.isArray(obligation?.triggers)
    ? obligation.triggers.map(objectOrNull).find(t => t?.kind === "periodic_review_due" && t.agent_id === agent) ?? null
    : null;
  const groups = new Map<string, {row: JsonObject; count: number; first: unknown}>();
  for (const row of evidence) {
    // Identical next steps can follow distinct repairs in different Turns.
    const source = unique.get(String(row.evidence_ref))!;
    const key = workWindow && objectOrNull(source._source_facts)?.turn_journal_key && isComparableWork(source)
      ? String(row.evidence_ref) : evidenceFactsKey(row);
    const group = groups.get(key);
    if (group) { group.count++; group.first = row.generated_at; }
    else groups.set(key, {row, count: 1, first: row.generated_at});
  }
  const candidates = [...groups.values()];
  const selected = new Set<typeof candidates[number]>();
  const reservedWorkRefs = new Set(
    selectRecentWorkLeads(request, workWindow, candidates.map(candidate => String(candidate.row.evidence_ref)), unique)
      .map(item => String(item.evidence_ref)),
  );
  for (const candidate of candidates) {
    if (reservedWorkRefs.has(String(candidate.row.evidence_ref)) && selected.size < MAX_EVIDENCE_ROWS) selected.add(candidate);
  }
  // Preserve observed result diversity, then distinct routes, then recency.
  // No prose classifier infers that an unchanged score proves a hypothesis false.
  for (const dimensions of [["result_class"], ["surface_id", "hypothesis_id", "probe_kind"]]) {
    const seen = new Set<string>();
    for (const candidate of candidates) {
      const progress = candidate.row.progress_observation as JsonObject | null;
      if (!progress) continue;
      const key = JSON.stringify(dimensions.map(field => progress[field] ?? null));
      if (!seen.has(key) && selected.size < MAX_EVIDENCE_ROWS) selected.add(candidate);
      seen.add(key);
    }
  }
  for (const candidate of candidates) {
    if (selected.size < MAX_EVIDENCE_ROWS) selected.add(candidate);
  }
  const chosen = candidates.filter(candidate => selected.has(candidate));
  const omitted = candidates.filter(candidate => !selected.has(candidate));
  const shownWorkKeys = new Set(chosen.map(({row}) => evidenceFactsKey(row)));
  const shown = chosen.flatMap(({row, count, first}) => {
    const repeat = repeatedByGroup.get(evidenceFactsKey(row));
    // Never remove an action whose matching work was omitted by the display cap.
    const represented = repeat && shownWorkKeys.has(repeat.workKey);
    if (represented && repeat.healthRepeated) return [];
    return [{
      generated_at: row.generated_at,
      evidence_ref: row.evidence_ref,
      summary: [...new Set([row.health_check, represented ? null : row.recommended_action].filter(Boolean))].join(" ") ||
        row.classification || "Recorded observation",
      ...(row.delivery_outcome ? {delivery_outcome: row.delivery_outcome} : {}),
      ...(row.progress_observation ? {coverage_ref: (row.progress_observation as JsonObject).fingerprint} : {}),
      ...(count > 1 ? {occurrences: count, first_observed_at: first} : {}),
      ...(agent ? {read_action: `${prefix} --format json history --goal-id ${goal} --agent-id ${agent} --evidence-ref ${row.evidence_ref}`} : {}),
    }];
  });
  const selectedCoverage = new Set(chosen.flatMap(({row}) => row.progress_observation
    ? [String((row.progress_observation as JsonObject).fingerprint)] : []));
  const ledger = [...coverage].filter(([key]) => selectedCoverage.has(key)).map(([, value]) => value);
  // Keep a directly executable action for a single row. Multiple rows share
  // only their command route; evidence text, identity and ordering stay intact.
  // This is same-response factoring, with no retained-context prerequisite.
  const evidenceReadTemplate = agent && shown.length > 1 && !prefix.includes("{evidence_ref}")
    ? `${prefix} --format json history --goal-id ${goal} --agent-id ${agent} --evidence-ref {evidence_ref}`
    : null;
  if (evidenceReadTemplate) for (const row of shown) delete row.read_action;
  const core = projectCoreGoal(request.goal_facts);
  const exploreBasis = projectStrideExploreBasis(request.explore_context, goal, agent);
  const workYardsticks = exploreBasis?.work_yardsticks;
  if (exploreBasis && Array.isArray(workYardsticks)) exploreBasis.work_yardsticks = publicYardstickCues(workYardsticks);
  const followthrough = agent
    ? decisionFollowthrough(rows, request.goal_facts, request.from_full_index === true, request.todo_items) : null;
  const metaGoalProjection = agent && request.todo_items != null
    ? projectTodoMetaGoals(rows, request, goal, agent, settled, measurements, workYardsticks) : undefined;
  const todoMetaGoals = metaGoalProjection?.entries ?? [];
  let reviewDigest: string | undefined;
  let todoBacklogHygiene: JsonObject | null = null;
  if (request.todo_items != null) {
    const todoItems = objects(request.todo_items, "Todo source");
    let observedAt: string;
    if (request.observed_at !== undefined && request.observed_at !== null) {
      observedAt = requireNonEmptyString(request.observed_at, "observed_at");
    } else if (rows.length > 0) {
      observedAt = String(rows[0]!.generated_at);
    } else {
      observedAt = new Date().toISOString();
    }
    const explicitDigests = request.triaged_backlog_hygiene_digests == null
      ? []
      : Array.isArray(request.triaged_backlog_hygiene_digests)
        ? request.triaged_backlog_hygiene_digests.filter((entry): entry is string => typeof entry === "string")
        : (() => { throw new EffectRuntimeRequestError("triaged_backlog_hygiene_digests must be an array"); })();
    const priorTriagedDigests = [
      ...new Set([...extractTriagedBacklogHygieneDigests(rows, agent), ...explicitDigests]),
    ];
    try {
      todoBacklogHygiene = projectTodoBacklogHygieneTriage({
        todos: todoItems,
        options: {
          observed_at: observedAt,
          agent_id: agent,
          max_findings: 16,
        },
        prior_triaged_digests: priorTriagedDigests,
      }, value => { reviewDigest = value; }) as unknown as JsonObject;
    } catch (error) {
      throw new EffectRuntimeRequestError(
        error instanceof Error ? error.message : String(error),
      );
    }
  }
  const reviewTrigger = Array.isArray(obligation?.triggers) ? obligation.triggers.map(objectOrNull)
    .find(trigger => trigger?.kind === UNCONDITIONED_BLOCKED_BACKLOG) : null;
  const reviewRevision = typeof reviewTrigger?.frontier_revision === "string"
    ? reviewTrigger.frontier_revision : undefined;
  const backlogReview = obligation && agent && Array.isArray(request.todo_items) &&
    typeof request.backlog_observed_at === "string" && (!reviewTrigger || reviewRevision)
    ? projectUnconditionedBlockedReview(request.todo_items, agent, request.backlog_observed_at,
      new Set(), reviewRevision)
    : null;
  const triageRecommended = objectOrNull(todoBacklogHygiene?.replan_triage_hint)?.triage_recommended === true;
  // The selected review's source can add compact numerical readback. Keep the
  // decision identity on its existing question and qualified history refs.
  const metaGoalBasis = todoMetaGoals.map(({current_passing_verification_ref: _passingRef, ...entry}) => ({...entry,
    evidence: (entry.evidence as JsonObject[]).map(({measurement_preview: _measurements, verification_result: _verification, ...evidence}) => evidence)}));
  const comparison = compareRecentWork(request, workWindow, shown, unique);
  const contextId = "replan-context-" + digest({goal, agent, obligationId, core: reviewCoreBasis(core, agent), ledger, shown, frontier,
    ...(comparison ? {work_comparison: comparison.examples} : {}),
    ...(evidenceReadTemplate ? {evidence_read_action_template: evidenceReadTemplate} : {}),
    stride_strategy: strideStrategy,
    ...(followthrough ? {decision_followthrough: followthrough} : {}),
    ...(backlogReview && reviewRevision ? {backlog_review_revision: backlogReview.frontier_revision} : {}),
    ...(metaGoalBasis.length ? {todo_meta_goals: metaGoalBasis} : {}),
    ...(exploreBasis ? {explore_basis: exploreBasis} : {}),
    ...(triageRecommended && reviewDigest ? {todo_backlog_hygiene_digest: reviewDigest} : {})});
  const context: JsonObject = {
    schema_version: CONTEXT_SCHEMA, context_id: contextId, goal_id: goal, agent_id: agent,
    obligation_id: obligationId, evidence_source: "compact_run_history", delivery: "host_projected",
    from_full_index: request.from_full_index === true,
    core_goal: core,
    evidence: shown, evidence_count: evidence.length, distinct_observation_count: candidates.length,
    ...(comparison ? {work_comparison: comparison} : {}),
    ...(evidenceReadTemplate ? {evidence_read_action_template: evidenceReadTemplate} : {}),
    evidence_truncated: omitted.length > 0,
    coverage_ledger: ledger, coverage_count: coverage.size, coverage_truncated: coverage.size > ledger.length,
    uncovered_frontier: frontier,
  };
  context.stride_strategy = strideStrategy;
  if (followthrough) context.decision_followthrough = followthrough;
  if (todoMetaGoals.length) context.todo_meta_goals = todoMetaGoals;
  if (backlogReview) context.backlog_hygiene = {
    ...backlogReview,
    truncated_finding_count: reviewTrigger?.truncated_finding_count ?? backlogReview.truncated_finding_count,
  };
  if (todoBacklogHygiene && !isCleanTodoBacklogHygieneProjection(todoBacklogHygiene)) {
    context.todo_backlog_hygiene = todoBacklogHygiene;
  }
  if (exploreBasis) context.explore_basis = metaGoalProjection?.workYardsticks
    ? {...exploreBasis, work_yardsticks: publicYardstickCues(metaGoalProjection.workYardsticks)} : exploreBasis;
  // Source-replayed supplemental pages qualify a proposal, not a new admission
  // context. They must not change the original context or bounded basis IDs.
  if (exploreBasis?.availability === "available" && request.explore_context != null) {
    const source = requireJsonObject(request.explore_context, "Explore stride source");
    if (source.review_pages !== undefined) context.explore_result_pages = source.review_pages;
    const replay = objectOrNull(source.review_graph);
    if (replay && Array.isArray(request.todo_items)) {
      const added = new Set(replay.added_nodes as string[]);
      const linked = request.todo_items.some(todo => Array.isArray(todo.explore_result_node_refs) &&
        todo.explore_result_node_refs.some((ref: string) => added.has(ref)));
      if (!linked) context.explore_admission_basis = projectStrideExploreBasis({...source, graph: replay}, goal, agent);
    }
  }
  if (omitted.length) context.omitted_evidence = {
    distinct_observation_count: omitted.length,
    newest_at: omitted[0].row.generated_at, oldest_at: omitted.at(-1)!.first,
    ...(agent ? {read_action: `${prefix} --format json history --goal-id ${goal} --agent-id ${agent} --limit ${input.length}`} : {}),
  };
  if (obligation) context.delivery_receipt = {schema_version: "replan_context_delivery_receipt_v0",
      context_id: contextId, obligation_id: obligationId, status: "delivered",
      delivered_by: "quota_host_projection"};
  if (context.todo_backlog_hygiene !== undefined) {
    validateTodoBacklogHygieneReport(context.todo_backlog_hygiene);
  }
  return context;
}
