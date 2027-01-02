import type { JsonObject } from "../effect_program.ts";
import { createHash } from "node:crypto";
import { CAPABILITY_DISCOVERY_GUIDANCE } from "../capabilities/goal_capability_organization.ts";
import { BARE_SHA256_PATTERN } from "../content_digest.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import lifecycle from "../goal_vision_lifecycle.json" with {type: "json"};
import { jsonObject, optionalNonEmptyString, requireJsonObject, requireNonEmptyString } from "../runtime_decode.ts";
import {canonicalAuthoritySha256} from "../coordination/authority_store_codec.ts";
import { AUTONOMOUS_VISION_CHANGE_RULE, GOAL_VISION_DURABLE_FIELDS, VISION_TODO_DELTA_ENTRY_LIMIT, visionAuthoringContract } from "../goals/vision_checkpoint.ts";
import { parseTodoTimestampMicros } from "../runtime_timestamp.ts";
import { TODO_COMPLETION_RECOVERIES } from "../todos/completion_state.ts";
import { id as todoId, pythonJson, readResume, taskClass } from "../todos/read_codec.ts";
import { indexInferredSuccessors } from "../todos/succession.ts";
import { readBlockedReviewRevision, UNCONDITIONED_BLOCKED_BACKLOG } from "../todos/backlog_hygiene.ts";
import {periodicReviewChoice, isLiveStrideDecisionSchema, normalizeStrideDecision, strideControlContract, strideReviewMismatch} from "./stride_policy.ts";
import { projectProgressDelta } from "./progress_delta.ts";

const PROGRESS_OUTCOMES = [
  "new_surface", "new_hypothesis", "new_probe_family", "new_runnable_successor",
  "coverage_backed_exploration_exhausted", "new_concrete_blocker", "coverage_backed_no_followup",
] as const;
const VISION_OUTCOMES = [
  "fresh_vision_path_outcome", "new_runnable_successor", "new_concrete_blocker",
  "coverage_backed_exploration_exhausted", "coverage_backed_no_followup",
] as const;
// Capability-owned evidence is never a default generic progress exit.
const CAPABILITY_OUTCOMES = ["capability_evidence_observed", "capability_duty_retired"] as const;
type SemanticOutcome = typeof PROGRESS_OUTCOMES[number] | typeof VISION_OUTCOMES[number] | typeof CAPABILITY_OUTCOMES[number];
const KNOWN_OUTCOMES: ReadonlySet<string> = new Set([...PROGRESS_OUTCOMES, ...VISION_OUTCOMES, ...CAPABILITY_OUTCOMES]);
// Outcomes that a renamed identifier alone can produce. An external progress
// review found the evaluated identifiers not serving the goal, so for that
// source they discharge only behind evidence ids absent from the whole
// obligation window, and never by replaying a claim already made in it.
const PROGRESS_IDENTITY_OUTCOMES: ReadonlySet<string> = new Set(["new_surface", "new_hypothesis", "new_probe_family"]);
const VISION_TRIGGERS = new Set([
  "vision_acceptance_gap", "vision_checkpoint_missing", "vision_outcome_checkpoint_required",
  "vision_successor_required", "required_agent_vision_missing",
]);
// A scoped review may quiet an unchanged, unbound open vision for one
// scheduler backoff window. Exact dependency waits are handled separately.
const VISION_GAP_RECHECK_MICROS = 60n * 60n * 1_000_000n;
export const ACCEPTANCE_HOLD_TRIGGERS = new Set(["goal_acceptance_stale", "goal_acceptance_unbound"]);
export const GOAL_OUTCOME_UNCOVERED_TRIGGER = "goal_outcome_uncovered";
// These review kinds carry no evidence window, capability or lifecycle duty.
// A vision gap dominates the ordinary outcome gap's discharge policy, so the
// same scalar receipt can retain a mixed review after its work links change.
const SCALAR_REVIEW_KINDS = new Set([GOAL_OUTCOME_UNCOVERED_TRIGGER, "vision_acceptance_gap", "monitor_no_change_streak"]);
const RECONSTRUCTIBLE_REVIEW_KINDS = new Set([
  ...SCALAR_REVIEW_KINDS, "periodic_review_due", UNCONDITIONED_BLOCKED_BACKLOG,
  "executor_handoff_replan_required", "held_frontier_bypass",
]);
const INCOMING_DELEGATION_REVIEW_KIND = "unlinked_incoming_delegation";
export const EXECUTOR_HANDOFF_REPLAN_KIND = "executor_handoff_replan_required";
export const HELD_FRONTIER_BYPASS_KIND = "held_frontier_bypass";

export function readHandoffReviewFrontierRevision(kind: unknown, value: unknown): string | null {
  return kind === EXECUTOR_HANDOFF_REPLAN_KIND && typeof value === "string" && BARE_SHA256_PATTERN.test(value)
    ? value : null;
}

export function readHeldFrontierBypassRevision(kind: unknown, value: unknown): string | null {
  return kind === HELD_FRONTIER_BYPASS_KIND && typeof value === "string" && BARE_SHA256_PATTERN.test(value)
    ? value : null;
}

// A revision belongs to a particular transfer, including a return to the same
// executor. All IO (host alias resolution, journals and publication) stays local.
function projectExecutorHandoff(request: JsonObject): JsonObject {
  const ledger = requireJsonObject(request.ledger, "executor handoff ledger");
  const current = jsonObject(ledger.active_executor);
  const pending = object(ledger.pending_cutover);
  const acknowledged = Array.isArray(ledger.acknowledged_revisions) ? ledger.acknowledged_revisions : [];
  const revision = readHandoffReviewFrontierRevision(EXECUTOR_HANDOFF_REPLAN_KIND, pending.frontier_revision);
  const reviewDue = pending.replan_required === true && revision && !acknowledged.includes(revision);
  // Check the same source before opening a replacement and again on the publication snapshot.
  const sourceThread = request.rotation_source;
  const bound = current?.native_session_id;
  const ownsSource = !bound || sourceThread === bound;
  const keepReview = Boolean(reviewDue && pending.to_executor === current?.executor_id);
  const canRotate = ledger.pending_cutover === null || keepReview;
  const settledSource = sourceThread === bound && ledger.pending_cutover === null;
  if (request.event === "pending") {
    if (sourceThread) return {allowed: request.require_settled === true ? settledSource : ownsSource && canRotate};
    return {review: reviewDue
      ? {agent_id: ledger.agent_id, frontier_revision: revision} : null};
  }

  const receiver = requireJsonObject(request.receiver, "executor handoff receiver");
  const target = requireNonEmptyString(receiver.executor_id, "executor_id");
  const session = receiver.native_session_id;
  const at = requireNonEmptyString(receiver.bound_at, "bound_at");
  const changes: JsonObject = {};
  if (request.event === "observe") {
    // A late result may neither rebind the receiver nor retire a later review.
    if (current && (current.executor_id !== target ||
        (session && current.native_session_id && session !== current.native_session_id))) return {changes};
    if (!current) changes.active_executor = receiver;
    const committed = request.turn_committed === true;
    if ((request.work_attempted === true || committed) && ledger.has_prior_work !== true) {
      changes.has_prior_work = true;
    }
    if (!committed || pending.to_executor !== target || !revision ||
        (pending.native_session_id && pending.native_session_id !== session)) return {changes};
    if (pending.replan_required === true && !(Array.isArray(request.triggers) && request.triggers.some(item => {
      const trigger = object(item);
      return readHandoffReviewFrontierRevision(trigger.kind, trigger.frontier_revision) === revision;
    }))) return {changes};
    changes.acknowledged_revisions = (acknowledged.includes(revision)
      ? acknowledged : [...acknowledged, revision]).slice(-16);
    changes.pending_cutover = null;
    return {changes};
  }

  // A bounded history can establish prior work, never erase a durable positive.
  const priorWork = ledger.has_prior_work === true || request.prior_work === true;
  const rotation = request.event === "cutover" && request.auto_rotation === true &&
    request.source_executor === target && (!current || current.executor_id === target);
  // A recovery requiring a fresh review must still own the exact, settled
  // source at publication. It cannot replace or inherit an outstanding review.
  if (rotation && request.explicit_replan === true && (!sourceThread || !settledSource || request.recover_empty === true)) {
    throw new EffectRuntimeRequestError("reviewed rotation requires the settled source thread");
  }
  const reconnect = request.recover_empty === true;
  // Direct ledger recording has no provider launch. Managed publication supplies the original thread.
  if ((request.event === "cutover" && sourceThread && (!rotation || !ownsSource || !session || session === sourceThread)) ||
      (rotation && !canRotate && !(reconnect && sourceThread))) {
    throw new EffectRuntimeRequestError("executor rotation no longer owns the source thread");
  }
  // Reopening a thread during a handoff must preserve the trigger already admitted for this Turn.
  if (request.event === "ensure" || (rotation && (reconnect || keepReview))) {
    if (!current?.executor_id) return {changes: {active_executor: receiver, has_prior_work: priorWork}};
    if (current.executor_id === target) {
      if (session && session !== current.native_session_id) {
        changes.active_executor = {...current, native_session_id: session};
        if (pending.to_executor === target) changes.pending_cutover = {...pending, native_session_id: session};
      }
      return {changes};
    }
  } else if (request.event !== "cutover") {
    throw new EffectRuntimeRequestError("unknown executor handoff event");
  }

  const source = (request.event === "cutover" && request.source_executor) || current?.executor_id;
  const from = source || "attached_handoff";
  // Preserve the v0 compact ASCII tuple, including non-ASCII native session IDs.
  const key = [ledger.goal_id, ledger.agent_id, from, target, session || "", at];
  const history = Array.isArray(ledger.cutover_history) ? [...ledger.cutover_history] : [];
  if (source && source !== target) history.push({from_executor: source, to_executor: target, cutover_at: at});
  return {changes: {
    active_executor: {...receiver, host: receiver.host || target.split(":", 1)[0]},
    has_prior_work: priorWork, cutover_history: history.slice(-16),
    pending_cutover: {
      frontier_revision: createHash("sha256").update(pythonJson(key)).digest("hex"),
      from_executor: from, to_executor: target, cutover_at: at, native_session_id: session,
      prior_transcript_path: request.prior_transcript_path ?? pending.prior_transcript_path ?? null,
      orientation_acknowledged: false,
      replan_required: request.explicit_replan === true || (!rotation && priorWork),
    },
  }};
}

export function readDelegationReviewFrontierRevision(kind: unknown, value: unknown): string | null {
  if (kind !== INCOMING_DELEGATION_REVIEW_KIND || typeof value !== "string" ||
      !/^[a-f0-9]{64}:[1-9][0-9]{0,15}$/.test(value)) return null;
  const revision = Number(value.slice(65));
  return Number.isSafeInteger(revision) ? value : null;
}

function delegationVersions(value: unknown): Map<string, number> | null {
  const versions = new Map<string, number>();
  for (const item of Array.isArray(value) ? value : [value]) {
    const key = readDelegationReviewFrontierRevision(INCOMING_DELEGATION_REVIEW_KIND, item);
    if (!key) return null;
    const [id, revision] = key.split(":");
    if (versions.has(id)) return null;
    versions.set(id, Number(revision));
  }
  return versions.size ? versions : null;
}

/** Only an addition or a higher revision can reopen review. A null prior
 * records no outstanding request. Missing evidence is not that observation. */
export function newDelegationReview(prior: unknown, pending: unknown): boolean {
  const next = delegationVersions(pending);
  if (!next) return false;
  if (prior === null) return true;
  const previous = delegationVersions(prior);
  if (!previous) return false;
  for (const [id, revision] of next) {
    if (revision > (previous.get(id) ?? 0)) return true;
  }
  return false;
}

export const AUTONOMOUS_REPLAN_DEFAULT_STOP_CONTRACT_ID = "autonomous_replan_default_v0";
export const AUTONOMOUS_REPLAN_DEFAULT_STOP_CONDITION =
  "stop only the affected path when required access, destructive git, production actions, " +
  "or owner-only decisions exceed existing user authority. Keep authorized private reads " +
  "within their storage and publication boundaries; do not expose credentials or disclose " +
  "private material beyond that authority. Continue independent authorized replan work " +
  "while honoring explicit stops";
export const AUTONOMOUS_REPLAN_DIGEST_COMPATIBILITY_STOP_CONDITION =
  "stop this replan path until a compatible reader validates its digest-bound review guard";
// Bounded anti-spin cooldown (seconds) for unclosed `as_needed` Vision gaps
// whose `replan_trigger_summary` is prose-only without a typed observable trigger.
export const AS_NEEDED_PROSE_VISION_ACK_COOLDOWN_SECONDS = 3600;
const EXTERNAL_REVIEW_TRIGGERS = new Set(["external_progress_review_drift"]);
export const FRESH_PATH_DISPOSITIONS = new Set(["continue", "no_change", "replan"]);
const PROGRESS_CLI_ARGS = "--progress-result-class <advanced|blocked|exploration_exhausted|no_followup> --progress-surface-id <surface-id> --progress-hypothesis-id <hypothesis-id> --progress-probe-kind <probe-kind> --progress-evidence-id <evidence-id>";
const VISION_CLI_ARGS = "--agent-vision-json '<path-to-evidence-linked-goal-vision-replan-contract-v0.json>'";

// Retain semantic boundaries, not a prescribed diagnosis or search strategy.
// The review supplies facts; the Agent chooses work, route and effort. This is
// guidance, not a second outcome qualifier or an executable priority gate.
const REPLAN_PLANNING_GUIDANCE = [
  "Review original intent, the operating objective and cumulative requirements, explicit user direction, " +
    "actual work and evidence, even with open Todos. Choose useful eligible work and its full marginal cost; " +
    "Todo order and provisional agent-created candidate rules are revisable. " +
    "A due review can keep the path or reorder or replace unfinished work. It never forces a pivot. " +
    `If a method is missing, ${CAPABILITY_DISCOVERY_GUIDANCE} ` +
    "Do not shrink requested goals or relax frozen acceptance, priorities, authority, budget or stops; " +
    "do not rewrite criteria after failure. Documents, peers and planning grant no authority.",
  "Claim achieved only with current authoritative evidence for every requirement. " +
    "Unproven, blocked, exhausted or superseded is not achieved; decisions and counts prove neither adoption nor improvement. " +
    "Keep negative results and local proxies scoped to their tested conditions. Before no_followup, review unmet acceptance. " +
    "If a reasonable in-scope next step remains, continue or replan without waiting for an assigned successor. " +
    "An empty Todo queue is not a scope limit. Otherwise explain why no such step remains; " +
    "do not invent work or consume budget merely to stay active.",
  "Use existing Vision/path_delta for evidence, judgment and justified no-change. " +
    "If responsibilities may change, check agent-directory --goal-id <goal> --agent-id <self> --routing-for <action-kind>. " +
    "Use goal-acceptance prepare-objective or native prepare_goal_objective for direct user changes to this Goal's purpose or lasting duties. " +
    "Keep commitments. Reconcile its Todos. Explicit new Goals use creation. Distinguish scope conflicts, evidence gaps and stale display. " +
    "Reuse pending proposals and inline facts. Read only missing context. No polls or per-Turn revision receipts. " +
    "Continue authorized work. Proposing forces no question. See goal-acceptance --help for owner apply and each peer's adoption. Proposals and adoption grant no authority. " +
    "Progress, Todo/route changes, diagnostics, polish or age alone need no revision.",
];

function object(value: unknown): JsonObject {
  return value && typeof value === "object" && !Array.isArray(value) ? value as JsonObject : {};
}
function strings(value: unknown): string[] {
  return Array.isArray(value) ? value.map(item => String(item ?? "").trim()).filter(Boolean) : [];
}
function triggerKinds(obligation: JsonObject): string[] {
  const triggers = Array.isArray(obligation.triggers) ? obligation.triggers : [];
  return triggers.map(trigger => String(object(trigger).kind ?? "").trim());
}
function receiptReviewKind(obligation: JsonObject): string | null {
  const kinds = triggerKinds(obligation);
  if (!kinds.length) return null;
  if (kinds.every(kind => SCALAR_REVIEW_KINDS.has(kind))) {
    // Preserve the current frontier's precedence, including Monitor-only
    // reviews, when selecting a scalar or digest-backed receipt source.
    return ["vision_acceptance_gap", "goal_outcome_uncovered", "monitor_no_change_streak"]
      .find(kind => kinds.includes(kind)) ?? null;
  }
  // A single current review can be revalidated by its kind and complete stop
  // contract without pretending that an old context is current. Mixed duties
  // retain their source-specific recovery instead of collapsing to one label.
  return kinds.length === 1 ? kinds[0] : null;
}
function hasCompleteReceiptTriggers(obligation: JsonObject): boolean {
  const kinds = triggerKinds(obligation);
  const omitted = obligation.omitted_trigger_kind_counts;
  if (omitted === undefined) return obligation.trigger_count === kinds.length;
  if (!omitted || typeof omitted !== "object" || Array.isArray(omitted)) return false;
  let count = kinds.length;
  for (const [kind, repeats] of Object.entries(omitted)) {
    if (!SCALAR_REVIEW_KINDS.has(kind) || !kinds.includes(kind) ||
        typeof repeats !== "number" || !Number.isSafeInteger(repeats) || repeats <= 0) return false;
    count += repeats;
  }
  return Number.isSafeInteger(count) && count === obligation.trigger_count;
}

// The compact receipt carries only the original review reasons and revisions;
// it cannot replay task text, reset a provider fence, or execute a successor.
export function parseDelegationReviewCheckpoints(value: unknown): JsonObject[] | null {
  if (typeof value !== "string" || value.length > 240) return null;
  const checkpoints: JsonObject[] = [];
  const kinds = new Set<string>();
  let hasVision = false;
  for (const entry of value.split(",")) {
    const separator = entry.indexOf(":");
    const kind = separator === -1 ? entry : entry.slice(0, separator);
    const revision = separator === -1 ? null : entry.slice(separator + 1);
    // The first checkpoint and a later gap carry different obligations.
    // Preserve the admitted kind even when the writeback fills the gap.
    const vision = kind === "vision_acceptance_gap" || kind === "vision_checkpoint_missing";
    if (vision && (hasVision || revision !== null)) return null;
    if (vision) hasVision = true;
    const outcome = kind === "goal_outcome_uncovered" && revision !== null && BARE_SHA256_PATTERN.test(revision);
    const delegation = readDelegationReviewFrontierRevision(kind, revision) !== null;
    if (!(vision || outcome || delegation) || kinds.has(kind)) return null;
    kinds.add(kind);
    checkpoints.push({kind, ...(revision === null ? {} : {frontier_revision: revision})});
  }
  if (!kinds.has(INCOMING_DELEGATION_REVIEW_KIND)) return null;
  return kinds.size === 1 || hasVision ? checkpoints : null;
}

export function parseReceiptReviewCheckpoints(kind: unknown, value: unknown): JsonObject[] | null {
  if (kind === INCOMING_DELEGATION_REVIEW_KIND) return parseDelegationReviewCheckpoints(value);
  if (kind === UNCONDITIONED_BLOCKED_BACKLOG && readBlockedReviewRevision(value)) {
    return [{kind, frontier_revision: value}];
  }
  if (readHandoffReviewFrontierRevision(kind, value) !== null
      || readHeldFrontierBypassRevision(kind, value) !== null) {
    return [{kind, frontier_revision: value}];
  }
  return null;
}

function packDelegationReviewCheckpoints(triggers: unknown[]): string | null {
  const entries = [];
  let delegationCount = 0;
  for (const value of triggers) {
    const trigger = object(value);
    if (typeof trigger.kind !== "string" || trigger.kind.includes(",") || trigger.kind.includes(":")) return null;
    if (trigger.kind === INCOMING_DELEGATION_REVIEW_KIND && ++delegationCount > 1) return null;
    const revision = trigger.frontier_revision;
    if (revision !== undefined && (typeof revision !== "string" || revision.includes(","))) return null;
    entries.push(revision === undefined ? trigger.kind : `${trigger.kind}:${revision}`);
  }
  // Multiple covered outcomes may share an exact frontier revision.
  const packed = [...new Set(entries)].join(",");
  return parseDelegationReviewCheckpoints(packed) === null ? null : packed;
}

function isExternalReview(obligation: JsonObject): boolean {
  return triggerKinds(obligation).some(kind => EXTERNAL_REVIEW_TRIGGERS.has(kind));
}

// Existing cadence and observed-stall triggers are decision checkpoints under
// the only live stride strategy. This does not detect stalls or force a pivot.
// A historical replan_context that recorded "off" (or omitted the strategy)
// cannot opt an obligation out of the review.
const STRIDE_REVIEW_TRIGGERS = new Set(["periodic_review_due", "typed_progress_repeat",
  "no_progress_streak", "repeated_action_loop", "external_progress_review_drift"]);
export function onlyPeriodic(obligation: JsonObject): boolean {
  const kinds = triggerKinds(obligation);
  return kinds.length === 1 && kinds[0] === "periodic_review_due" &&
    (obligation.trigger_count === undefined && obligation.omitted_trigger_kind_counts === undefined ||
      hasCompleteReceiptTriggers(obligation));
}

interface PeriodicSingleTodoStreak {
  todo_id: string;
  consecutive_turns: number;
  review_windows: number;
  threshold: number;
}

function periodicSingleTodoStreak(obligation: JsonObject): PeriodicSingleTodoStreak | null {
  const triggers = Array.isArray(obligation.triggers) ? obligation.triggers : [];
  for (const raw of triggers) {
    const trigger = object(raw);
    if (trigger.kind !== "periodic_review_due") continue;
    const todo = typeof trigger.single_todo_id === "string" ? trigger.single_todo_id.trim() : "";
    const turns = trigger.single_todo_consecutive_turns;
    const windows = trigger.single_todo_review_windows;
    const threshold = trigger.threshold;
    if (todo && typeof turns === "number" && Number.isSafeInteger(turns) &&
        typeof windows === "number" && Number.isSafeInteger(windows) && windows >= 2 &&
        typeof threshold === "number" && Number.isSafeInteger(threshold) && threshold >= 2 &&
        turns >= threshold * 2) {
      return {todo_id: todo, consecutive_turns: turns, review_windows: windows, threshold};
    }
  }
  return null;
}

// Compare the prepared durable Vision, never mutable evidence IDs, counters,
// path narration or patch summaries. History refs keep their original meaning.
export function retainedVision(vision: JsonObject): JsonObject | null {
  const patch = object(vision.vision_patch);
  const entries = strings(vision.todo_delta);
  if (!patch.acceptance_summary || !["continue", "no_change"].includes(String(object(vision.path_delta).outcome)) ||
      !entries.length || entries.length > VISION_TODO_DELTA_ENTRY_LIMIT ||
      !entries.every(entry => /^retain\s*:\s*[a-z0-9][a-z0-9._:-]{0,127}$/i.test(entry))) return null;
  return {todo_ids: entries.map(entry => entry.slice(entry.indexOf(":") + 1).trim()),
    vision_digest: canonicalAuthoritySha256(GOAL_VISION_DURABLE_FIELDS.map(key => patch[key] ?? null))};
}

// Full-history replay can qualify a source citation outside the display cap.
function citesRetainedWork(ids: string[], follow: JsonObject, stride: JsonObject | null, replay: unknown): boolean {
  const citations = strings(object(stride?.previous_review).evidence_refs);
  const rows = object(replay).citations;
  if (Array.isArray(rows)) return rows.some(row => object(row).declared_work === true &&
    strings(object(row).linked_todo_ids).some(id => ids.includes(id)));
  return Array.isArray(follow.planned_work) && follow.planned_work.map(object).some(row =>
    ids.includes(String(row.todo_id)) && [...strings(row.observation_refs), ...strings(row.ordinary_evidence_refs)]
      .some(ref => citations.includes(ref)));
}

function requiresStrideDecision(obligation: JsonObject): boolean {
  return triggerKinds(obligation).some(kind => STRIDE_REVIEW_TRIGGERS.has(kind));
}

/** Route only a revalidated canonical transition to its original Turn guard.
 * A successor frontier duty stays with the next decision; this receipt cannot
 * discharge an unrelated duty or certify completion of the settlement Todo.
 */
function historicalAckDelta(
  request: JsonObject, candidateSource: JsonObject, selected: string,
): JsonObject | null {
  if (request.guard_scoped !== true) return null;
  const goal = typeof request.goal_id === "string" ? request.goal_id.trim() : "";
  const agent = typeof request.agent_id === "string" ? request.agent_id.trim() : "";
  const guardTurn = typeof request.guard_turn_instance_id === "string"
    ? request.guard_turn_instance_id.trim() : "";
  const admitted = typeof request.guard_recorded_at === "string"
    ? parseTodoTimestampMicros(request.guard_recorded_at) : null;
  if (!goal || !agent || !guardTurn || admitted === null) return null;
  const ack = object(candidateSource.historical_ack);
  const delta = object(ack.semantic_delta);
  const ackTurn = typeof ack.turn_instance_id === "string" ? ack.turn_instance_id.trim() : "";
  const generated = typeof ack.generated_at === "string"
    ? parseTodoTimestampMicros(ack.generated_at) : null;
  // A generated_at that is already strictly later proves order on its own.
  // The compact run clock is whole seconds, so a stamp inside the admission
  // second can be either side of a fractional guard_recorded_at. That
  // candidate needs the original refresh_state event, bound to this Goal,
  // Agent, obligation, and ACK Turn, with both its recorded time and its
  // log position after admission. Missing or conflicting order stays pending.
  const admissionSecond = admitted / 1_000_000n * 1_000_000n;
  const preciseLater = generated !== null && generated > admitted;
  const sameSecond = generated !== null && generated % 1_000_000n === 0n &&
    generated >= admissionSecond && !preciseLater;
  const written = typeof ack.writeback_recorded_at === "string"
    ? parseTodoTimestampMicros(ack.writeback_recorded_at) : null;
  const writebackAfterAdmission = sameSecond && written !== null && written > admitted &&
    ack.writeback_follows_admission === true && ack.writeback_goal_id === goal &&
    ack.writeback_agent_id === agent && ack.writeback_turn_instance_id === ackTurn &&
    ack.writeback_obligation_id === selected;
  const afterAdmission = preciseLater || writebackAfterAdmission;
  const outcomes = strings(delta.outcomes);
  const satisfying = strings(delta.satisfying_outcomes);
  return ack.schema_version === "autonomous_replan_ack_v0" && ack.recorded === true &&
    ack.goal_id === goal && ack.agent_id === agent && ackTurn && ackTurn !== guardTurn &&
    generated !== null && afterAdmission &&
    delta.schema_version === "replan_semantic_delta_v0" && delta.accepted === true &&
    delta.obligation_id === selected && outcomes.length > 0 && satisfying.length > 0 &&
    outcomes.every(outcome => KNOWN_OUTCOMES.has(outcome)) &&
    satisfying.every(outcome => outcomes.includes(outcome)) ? delta : null;
}

function projectTurnTransition(request: JsonObject): JsonObject {
  if (typeof request.guard_scoped !== "boolean" || !Array.isArray(request.transition_candidates)) {
    throw new EffectRuntimeRequestError("turn transition requires a scoped guard and source-bound transition candidates");
  }
  const selected = optionalNonEmptyString(request.selected_obligation_id, "selected_obligation_id");
  if (selected !== null && !/^replan-[a-f0-9]{16}$/.test(selected)) {
    throw new EffectRuntimeRequestError("selected replan obligation id is malformed");
  }
  let delta: JsonObject | null = null;
  if (request.guard_scoped && selected !== null) {
    for (const value of request.transition_candidates) {
      const candidateSource = object(value);
      const historical = historicalAckDelta(request, candidateSource, selected);
      if (historical !== null) {
        delta = historical;
        break;
      }
      const sourceObligation = object(candidateSource.obligation);
      if (sourceObligation.obligation_id !== selected) continue;
      if (requiresStrideDecision(sourceObligation)) continue;
      const ack = object(candidateSource.ack);
      const candidate = object(ack.semantic_delta);
      if (ack.schema_version === "autonomous_replan_ack_v0" &&
          ack.recorded === true && ack.source === "todo_replan_successor_transition" &&
          candidate.schema_version === "replan_semantic_delta_v0" &&
          candidate.accepted === true && candidate.obligation_id === selected &&
          strings(candidate.outcomes).includes("new_runnable_successor") &&
          strings(candidate.satisfying_outcomes).includes("new_runnable_successor") &&
          String(candidate.successor_todo_id ?? "").trim()) {
        delta = candidate;
        break;
      }
    }
  }
  return {semantic_delta: delta};
}

/** Reconstruct only the exact lifecycle source which could be open at admission.
 * Canonical no-follow-up reentry preserves the original completion identity.
 * The selected obligation digest additionally binds Todo and completion identities.
 */
function lifecycleSource(request: JsonObject): JsonObject {
  const agent = optionalNonEmptyString(request.agent_id, "agent_id");
  const admitted = typeof request.guard_recorded_at === "string"
    ? parseTodoTimestampMicros(request.guard_recorded_at) : null;
  if (!agent || admitted === null || !Array.isArray(request.items)) return {items: [], settled: false};
  // Canonical Todo updates use whole seconds. A closeout in the admission
  // second is possible; the exact obligation digest must still prove identity.
  // Older terminal rows were already absent from the admitted frontier.
  const admissionSecond = admitted / 1_000_000n * 1_000_000n;
  // The admitted summary also closes a gap through inferred resume/unblock
  // edges. Reuse the succession owner's index, with its active-generation
  // identity rule, so a row which already had a successor cannot re-enter the
  // reconstructed source and break the admitted obligation digest.
  const generations = new Map<string, JsonObject>();
  for (const item of request.items.map(object)) {
    const key = todoId(item.todo_id);
    if (key && ((item.archive_state ?? "active") === "active" || !generations.has(key))) generations.set(key, item);
  }
  const inferred = indexInferredSuccessors([...generations.values()].map(item => {
    const resume = readResume(item.resume_when) ?? "";
    const updated = typeof item.updated_at === "string" ? parseTodoTimestampMicros(item.updated_at) : null;
    // A successor bound to this review can add its dependency after admission.
    // It closes the live frontier, but cannot remove the admitted source. The
    // exact original trigger/digest checks below still fence reconstruction.
    // This review id is created at admission, and canonical Todo timestamps are
    // whole seconds, so an updated_at in the admission second or later is
    // post-admission (the same bound closeout already uses). An earlier
    // second, a different review, or a missing or invalid timestamp keeps the
    // existing edge.
    const reviewSuccessor = typeof request.selected_obligation_id === "string" &&
      item.replan_obligation_id === request.selected_obligation_id &&
      item.claimed_by === agent && item.last_actor_agent_id === agent &&
      updated !== null && updated >= admissionSecond;
    return {id: todoId(item.todo_id), advancement: taskClass(item) === "advancement_task",
      unblocks: reviewSuccessor ? null : todoId(item.unblocks_todo_id),
      resumes: !reviewSuccessor && resume.startsWith("todo_done:") ? todoId(resume.slice(10)) : null};
  }));
  const items = request.items.map(object).filter(item => {
    const completed = typeof item.completed_at === "string" ? parseTodoTimestampMicros(item.completed_at) : null;
    const updated = typeof item.updated_at === "string" ? parseTodoTimestampMicros(item.updated_at) : null;
    return item.status === "done" && item.done === true &&
      (item.archive_state ?? "active") === "active" && item.task_class === "advancement_task" &&
      item.claimed_by === agent && item.last_actor_agent_id === agent &&
      completed !== null && completed <= admitted &&
      strings(item.successor_todo_ids).length === 0 && !item.superseded_by &&
      !inferred.get(todoId(item.todo_id) ?? "")?.length &&
      // Either canonical closeout path can finish after this review was
      // admitted. The exact trigger/identity checks below still own reentry.
      (item.no_followup !== true || (TODO_COMPLETION_RECOVERIES.some(recovery => recovery === item.completion_recovery) &&
        updated !== null && updated >= admissionSecond));
  }).sort((left, right) => {
    // Terminal reentry changes updated_at, never the original completed_at.
    // Restore the original summary's ordering before its three-trigger bound.
    const a = parseTodoTimestampMicros(String(left.completed_at))!;
    const b = parseTodoTimestampMicros(String(right.completed_at))!;
    return a === b ? Number(right.index ?? 0) - Number(left.index ?? 0) : a > b ? -1 : 1;
  });
  const settled = items.length > 0 && items.slice(0, 3).every(item =>
    item.no_followup === true && item.completion_continuation === "no_followup" &&
    typeof item.todo_id === "string" && !!item.todo_id &&
    typeof item.completion_turn_key === "string" && !!item.completion_turn_key &&
    TODO_COMPLETION_RECOVERIES.some(recovery => recovery === item.completion_recovery));
  return {items, settled};
}

function lifecycleObligation(request: JsonObject): JsonObject | null {
  const obligation = object(request.obligation);
  if (obligation.obligation_id !== request.selected_obligation_id ||
      obligation.resolution_mode !== "todo_lifecycle_settlement") return null;
  const source = lifecycleSource(request);
  const items = source.items as JsonObject[];
  const triggers = Array.isArray(obligation.triggers) ? obligation.triggers.map(object) : [];
  if (items.length === 0 ||
      (typeof request.lifecycle_settled === "boolean" && request.lifecycle_settled !== source.settled) ||
      triggers.length !== Math.min(3, items.length) ||
      triggers.some((trigger, index) => trigger.kind !== "completed_advancement_without_successor" ||
        trigger.agent_id !== request.agent_id || trigger.todo_id !== items[index].todo_id ||
        // Admission records a Todo without a completion key as null; the Todo row omits the key.
        (trigger.completion_turn_key ?? null) !== (items[index].completion_turn_key ?? null))) return null;
  // New independent work may change the frontier before the admitted lifecycle
  // is closed. Preserve its exact pending actions; recovery is not settlement.
  if (source.settled !== true) {
    return {...obligation, required: true, selection_binding: "heartbeat_receipt"};
  }
  const context = object(obligation.replan_context);
  const reason = "The exact completed Todo lifecycle is settled. Reassess the original acceptance with evidence, then write back and settle this Turn once; do not repeat the original work.";
  return {...obligation, required: true, selection_binding: "heartbeat_receipt",
    resolution_mode: "receipt_bound_replan_settlement", satisfying_semantic_outcomes: [...VISION_OUTCOMES],
    recommended_action: reason, todo_actions: [], guidance_actions: [reason],
    settlement_action_packet: {
      schema_version: "replan_action_packet_v0", obligation_id: obligation.obligation_id,
      decision: "vision_outcome_checkpoint_required", settlement_only: true,
      required_outcome: "durable_writeback_receipt", semantic_delta: null,
      ...(context.context_id ? {stride_control: strideControlContract(context, obligation.obligation_id)} : {}),
      writeback_contract: {preferred_input: "evidence_linked_vision_path",
        cli_semantic_args: VISION_CLI_ARGS, vision_authoring: visionAuthoringContract(true),
        required_fields: ["vision_patch.acceptance_summary", "path_delta.outcome", "path_delta.evidence_refs",
          "agent_vision.stride_decision"],
        path_outcomes: [...FRESH_PATH_DISPOSITIONS], rule: reason},
    }};
}

/** A changed frontier cannot rebind work already admitted by a Turn receipt.
 * Current canonical transition candidates must carry their original source
 * obligation. After validated writeback the settlement owner's replay phase,
 * not another frontier proof, is authoritative for the remaining debit.
 */
function preserveReceiptBoundObligation(request: JsonObject): JsonObject {
  const selected = optionalNonEmptyString(request.selected_obligation_id, "selected_obligation_id");
  const current = request.current_obligation == null ? null
    : requireJsonObject(request.current_obligation, "current_obligation");
  if (selected === null) return {obligation: request.guard_scoped === true ? null : current};
  if (!/^replan-[a-f0-9]{16}$/.test(selected) || typeof request.guard_scoped !== "boolean" ||
      !Array.isArray(request.transition_candidates) ||
      ![null, "open", "settlement_pending"].includes(request.replay_phase as string | null)) {
    throw new EffectRuntimeRequestError("receipt-bound replan facts are malformed");
  }
  const writebackCommitted = request.replay_phase === "settlement_pending";
  let original: JsonObject | null = null;
  let openVisionReview: JsonObject | null = null;
  let recoveredLifecycle: JsonObject | null = null;
  let delta: JsonObject | null = null;
  let historicalAckRecorded = false;
  const candidates = writebackCommitted ? [] : request.transition_candidates;
  for (const value of candidates) {
    const candidate = object(value);
    const obligation = object(candidate.obligation);
    if (request.guard_scoped && object(candidate.source_obligation).resolution_mode === "todo_lifecycle_settlement") {
      const recovered = lifecycleObligation({...candidate, obligation: candidate.source_obligation,
        selected_obligation_id: selected, agent_id: request.agent_id});
      if (recovered) recoveredLifecycle = recovered;
    }
    const historical = historicalAckDelta(request, candidate, selected);
    if (historical !== null) {
      delta = historical;
      historicalAckRecorded = true;
      break;
    }
    if (obligation.obligation_id !== selected) continue;
    if (request.guard_scoped && candidate.reconstructed_vision_review === true &&
        obligation.schema_version === "autonomous_replan_obligation_v0" && obligation.required === true &&
        typeof request.agent_id === "string" && request.agent_id.trim() &&
        obligation.agent_id === request.agent_id && obligation.resolution_mode == null &&
        obligation.capability_guard == null) {
      const kinds = triggerKinds(obligation);
      if (kinds.some(kind => VISION_TRIGGERS.has(kind)) &&
          kinds.every(kind => VISION_TRIGGERS.has(kind) || kind === "goal_outcome_uncovered")) {
        openVisionReview = obligation;
      }
    }
    if (!requiredSemanticOutcomes(obligation).includes("new_runnable_successor")) continue;
    const result = projectTurnTransition({guard_scoped: request.guard_scoped,
      selected_obligation_id: selected, transition_candidates: [candidate],
      goal_id: request.goal_id,
      agent_id: request.agent_id, guard_recorded_at: request.guard_recorded_at,
      guard_turn_instance_id: request.guard_turn_instance_id});
    if (result.semantic_delta !== null) {
      original = obligation;
      delta = result.semantic_delta as JsonObject;
      break;
    }
  }
  if (delta !== null || writebackCommitted) {
    const reason = writebackCommitted
      ? "The original Turn writeback is verified. Settle its existing quota receipt once; do not repeat work or select its successor."
      : historicalAckRecorded
      ? "A later durable Turn accepted this exact review. Record only the original Turn writeback and settle its receipt; do not repeat work or borrow the current frontier."
      : "The original Turn has a revalidated canonical successor transition. Finish its writeback before any quota debit; do not repeat planning or execute the successor.";
    return {obligation: {
      ...(original ?? {}), required: true, obligation_id: selected,
      // The validated receipt belongs to this lane. After writeback the live
      // trigger may disappear; do not assign its remaining settlement to a peer.
      ...(request.agent_id ? {agent_id: requireNonEmptyString(request.agent_id, "agent_id")} : {}),
      selection_binding: "heartbeat_receipt", recommended_action: reason,
      resolution_mode: "receipt_bound_replan_settlement", todo_actions: [], guidance_actions: [reason],
      settlement_action_packet: {
        schema_version: "replan_action_packet_v0", obligation_id: selected,
        decision: writebackCommitted ? "settlement_pending"
          : historicalAckRecorded ? "historical_ack_recorded" : "successor_transition_recorded",
        required_outcome: writebackCommitted ? "quota_spend_receipt" : "durable_writeback_receipt",
        successor_todo_id: delta?.successor_todo_id ?? null,
        semantic_delta: delta, settlement_only: true,
        writeback_contract: {
          preferred_input: writebackCommitted ? "verified_replan_writeback"
            : historicalAckRecorded ? "exact_historical_ack" : "canonical_successor_transition",
          cli_semantic_args: "--vision-unchanged-reason 'The canonical successor changes the path; original acceptance remains open.'",
          rule: reason,
        },
      },
    }};
  }
  // A canonical successor can satisfy the original review without rewriting
  // its completed Todo. With no such receipt, keep the lifecycle recovery.
  if (recoveredLifecycle !== null) return {obligation: recoveredLifecycle};
  if (current?.obligation_id === selected) {
    return {obligation: {...current, selection_binding: "heartbeat_receipt"}};
  }
  // Only an existing receipt may use the exact legacy identity reconstructed
  // from current canonical acceptance sources. Keep its original settlement.
  if (request.guard_scoped && current?.legacy_obligation_id === selected &&
      triggerKinds(current).some(kind => ACCEPTANCE_HOLD_TRIGGERS.has(kind))) {
    return {obligation: {...current, obligation_id: selected, selection_binding: "heartbeat_receipt"}};
  }
  // Another review may own the live frontier while the canonical Vision
  // gaps still reconstruct the admitted review. Keep its full checks and
  // require a fresh qualifying outcome before settlement.
  if (openVisionReview !== null) {
    return {obligation: {...openVisionReview, selection_binding: "heartbeat_receipt"}};
  }
  // Work-link maintenance can remove this frontier-only review before its
  // writeback. The exact receipt retains its typed kind, never raw task prose
  // or an old decision context. Other duties keep their canonical owners.
  const review = object(request.receipt_review);
  const reviewKind = typeof review.kind === "string" ? review.kind : "";
  const reviewStop = typeof review.stop_condition === "string"
    ? review.stop_condition : null;
  const reviewDigest = typeof review.stop_condition_sha256 === "string"
    ? review.stop_condition_sha256 : "";
  const reviewContractId = typeof review.stop_contract_id === "string"
    ? review.stop_contract_id : "";
  const reviewContractStop = reviewContractId === AUTONOMOUS_REPLAN_DEFAULT_STOP_CONTRACT_ID &&
      BARE_SHA256_PATTERN.test(reviewDigest) &&
      createHash("sha256").update(AUTONOMOUS_REPLAN_DEFAULT_STOP_CONDITION, "utf8").digest("hex") === reviewDigest
    ? AUTONOMOUS_REPLAN_DEFAULT_STOP_CONDITION : null;
  const checkpoints = parseReceiptReviewCheckpoints(reviewKind, review.trigger_checkpoints);
  const checkpointStop = reviewContractStop ?? (reviewStop && reviewStop.length <= 240 &&
      reviewStop !== AUTONOMOUS_REPLAN_DIGEST_COMPATIBILITY_STOP_CONDITION ? reviewStop : null);
  if (request.guard_scoped &&
      checkpoints !== null && (checkpoints.length > 1 || reviewStop !== null
        || reviewKind === EXECUTOR_HANDOFF_REPLAN_KIND || reviewKind === HELD_FRONTIER_BYPASS_KIND) &&
      checkpointStop !== null && typeof request.agent_id === "string" && request.agent_id.trim()) {
    return {obligation: {schema_version: "autonomous_replan_obligation_v0",
      required: true, obligation_id: selected, agent_id: request.agent_id,
      stop_condition: checkpointStop, triggers: checkpoints,
      selection_binding: "heartbeat_receipt"}};
  }
  const currentReviewKind = current === null ? null : receiptReviewKind(current);
  const currentStop = current === null || typeof current.stop_condition !== "string"
    ? null : current.stop_condition;
  // A newer request or revision may produce the same kind and stop clause.
  // Its frontier must never be borrowed to close this admitted review.
  if (request.guard_scoped && current !== null && reviewKind !== INCOMING_DELEGATION_REVIEW_KIND &&
      reviewKind !== UNCONDITIONED_BLOCKED_BACKLOG && reviewKind !== EXECUTOR_HANDOFF_REPLAN_KIND &&
      reviewKind !== HELD_FRONTIER_BYPASS_KIND &&
      currentReviewKind === reviewKind &&
      currentStop !== null && (currentStop === reviewStop ||
        (BARE_SHA256_PATTERN.test(reviewDigest) &&
          createHash("sha256").update(currentStop, "utf8").digest("hex") === reviewDigest)) &&
      current.schema_version === "autonomous_replan_obligation_v0" && current.required === true &&
      typeof request.agent_id === "string" && request.agent_id.trim() &&
      current.agent_id === request.agent_id && current.resolution_mode == null &&
      current.capability_guard == null) {
    // The frontier regenerated the review identity while its kind and complete
    // stop contract stayed unchanged.  Preserve the receipt's settlement id,
    // but retain the current obligation and context so recovery never claims
    // that an old context snapshot is still current.
    const rebound: JsonObject = {...current, obligation_id: selected,
      selection_binding: "heartbeat_receipt"};
    if (current.obligation_id !== selected) {
      // The current context and its delivery receipt were derived under the
      // regenerated frontier id.  Returning them under the old settlement id
      // would create an internally inconsistent packet.  The quota context
      // owner reattaches a fresh context from current status after this typed
      // identity projection; no historical context snapshot is replayed.
      delete rebound.replan_context;
    }
    return {obligation: rebound};
  }
  if (request.guard_scoped && SCALAR_REVIEW_KINDS.has(reviewKind) &&
      reviewStop !== null && reviewStop.trim() && (reviewStop === reviewContractStop || reviewStop.length <= 240) &&
      typeof request.agent_id === "string" && request.agent_id.trim()) {
    return {obligation: {schema_version: "autonomous_replan_obligation_v0",
      required: true, obligation_id: selected, agent_id: request.agent_id,
      stop_condition: reviewStop, triggers: [{kind: reviewKind}],
      selection_binding: "heartbeat_receipt"}};
  }
  if (request.guard_scoped && (current === null || reviewKind === UNCONDITIONED_BLOCKED_BACKLOG) &&
      RECONSTRUCTIBLE_REVIEW_KINDS.has(reviewKind) && reviewContractStop !== null &&
      typeof request.agent_id === "string" && request.agent_id.trim()) {
    return {obligation: {schema_version: "autonomous_replan_obligation_v0",
      required: true, obligation_id: selected, agent_id: request.agent_id,
      stop_condition: reviewContractStop,
      triggers: [{kind: reviewKind}], selection_binding: "heartbeat_receipt"}};
  }
  throw new EffectRuntimeRequestError(
    "heartbeat receipt settlement identity conflicts with the current autonomous replan obligation",
    "heartbeat_receipt_identity_conflict",
  );
}

/** One outcome policy for host projection and write-time discharge. */
export function requiredSemanticOutcomes(obligation: JsonObject): SemanticOutcome[] {
  const kinds = triggerKinds(obligation);
  const acceptanceHold = kinds.some(kind => ACCEPTANCE_HOLD_TRIGGERS.has(kind));
  const declared = strings(obligation.satisfying_semantic_outcomes);
  if (declared.length) {
    if (declared.some(value => !KNOWN_OUTCOMES.has(value))) {
      throw new EffectRuntimeRequestError("satisfying_semantic_outcomes contains an unknown typed outcome");
    }
    if (declared.some(value => (CAPABILITY_OUTCOMES as readonly string[]).includes(value)) &&
      object(obligation.capability_guard).schema_version !== "semantic_replan_capability_guard_v0") {
      throw new EffectRuntimeRequestError("capability evidence requires a bound owning capability");
    }
    if (acceptanceHold && declared.some(value => !["new_runnable_successor", "new_concrete_blocker"].includes(value))) {
      throw new EffectRuntimeRequestError("acceptance recovery cannot widen its typed outcomes");
    }
    return [...new Set(declared)] as SemanticOutcome[];
  }
  if (acceptanceHold) return ["new_runnable_successor", "new_concrete_blocker"];
  if (kinds.some(kind => VISION_TRIGGERS.has(kind))) return [...VISION_OUTCOMES];
  // Periodic and long-chain reviews may retain existing runnable work. The
  // vision decision must close the checkpoint without manufacturing another
  // successor or progress identifier. Keep previously legal progress exits.
  // An enabled stall review can also retain the unfinished useful experiment
  // after a current evidenced decision, without inventing progress or a Todo.
  // Explicit capability/acceptance outcome restrictions above still apply.
  return requiresStrideDecision(obligation) || kinds.some(kind => kind === "long_todo_chain" ||
    kind === "periodic_review_due" || kind === "workspace_guard_stall" ||
    kind === EXECUTOR_HANDOFF_REPLAN_KIND || kind === HELD_FRONTIER_BYPASS_KIND ||
    kind === UNCONDITIONED_BLOCKED_BACKLOG || EXTERNAL_REVIEW_TRIGGERS.has(kind))
    ? ["fresh_vision_path_outcome", ...PROGRESS_OUTCOMES] : [...PROGRESS_OUTCOMES];
}

function writebackProjection(required: SemanticOutcome[], externalReview: boolean): JsonObject {
  // This chooses a usable refresh path, not the only legal exit. Successor and
  // terminal alternatives still have their own typed transitions and gates.
  if (externalReview) {
    return {
      cli_semantic_args: PROGRESS_CLI_ARGS,
      writeback_contract: {
        preferred_input: "typed_progress_observation",
        alternative_input: "evidence_linked_vision_path",
        alternative_cli_semantic_args: VISION_CLI_ARGS,
        vision_authoring: visionAuthoringContract(true),
        path_outcomes: [...FRESH_PATH_DISPOSITIONS],
        identity_outcomes_require_new_evidence: true,
        rule: "Consecutive evaluated transitions did not serve the goal contract. Discharge with a typed observation whose new surface, hypothesis or probe family cites at least one evidence id absent from every claim in the obligation window, a new concrete blocker, or coverage-backed terminal state; or author an evidence-linked vision path (continue, no_change or replan) from observed evidence when the plan should stand. Renamed identifiers over the window's evidence ids, or a claim already made in the window, do not discharge.",
      },
    };
  }
  if (required.includes("fresh_vision_path_outcome")) {
    return {
      cli_semantic_args: VISION_CLI_ARGS,
      writeback_contract: {
        preferred_input: "evidence_linked_vision_path",
        vision_authoring: visionAuthoringContract(true),
        required_fields: ["vision_patch.acceptance_summary", "path_delta.outcome", "path_delta.evidence_refs",
          "agent_vision.stride_decision"],
        path_outcomes: [...FRESH_PATH_DISPOSITIONS],
        rule: "First reuse observed evidence valid for current source/acceptance; probe missing, stale or insufficient evidence. Write a JSON file with acceptance summary and evidence-linked path outcome, then run bound refresh and spend. An unchanged reason alone is insufficient. Explicit validation gates and other required_any_of contracts apply.",
      },
    };
  }
  // A successor can reuse the checkpoint. If it carries a replacement packet,
  // the same durable-field guard applies even without a fresh Vision duty.
  return {cli_semantic_args: PROGRESS_CLI_ARGS, writeback_contract:
    required.includes("new_runnable_successor") ? {rule: AUTONOMOUS_VISION_CHANGE_RULE} : {}};
}

/** A named Vision belongs to one lane even when Todo lineage or timestamps coincide. */
export function visionGapMatchesAgent(gap: JsonObject, agent: unknown): boolean {
  return gap.agent_id == null || (typeof gap.agent_id === "string" && !!gap.agent_id.trim() && gap.agent_id === agent);
}

function isProseOnlyAsNeededVisionGap(gap: JsonObject): boolean {
  if (gap.kind !== "vision_acceptance_gap") return false;
  if (gap.advancement_policy !== "as_needed") return false;
  const hasTypedTrigger = gap.typed_trigger != null ||
    (typeof gap.typed_trigger_kind === "string" && gap.typed_trigger_kind.trim().length > 0) ||
    (Array.isArray(gap.typed_triggers) && gap.typed_triggers.length > 0);
  return !hasTypedTrigger;
}

/** Outcome gaps bind the canonical Agent's complete requirements/work set.
 * Canonical acceptance holds bind their own exact owner-revision checkpoints;
 * a formal accepted obligation covers that same hold after a display edit.
 * Ordinary Vision evidence and legacy hold ACKs retain source timestamps.
 * Unclosed `as_needed` visions with prose-only trigger summaries use a bounded
 * anti-spin cooldown when an evaluation clock (`now`/`evaluated_at`) is given,
 * preventing tight spin loops without silencing open acceptance gaps forever.
 * Every source must be covered independently by the same accepted writeback.
 */
function acknowledgeVisionEvidence(request: JsonObject): JsonObject {
  if (!Array.isArray(request.acceptance_gaps)) {
    throw new EffectRuntimeRequestError("vision ACK requires acceptance_gaps");
  }
  const ack = object(request.ack);
  const delta = object(ack.semantic_delta);
  const timestamp = (value: unknown): bigint | null => typeof value === "string" &&
    /(?:Z|[+-]\d{2}:\d{2})$/.test(value) ? parseTodoTimestampMicros(value) : null;
  const acknowledgedAt = timestamp(ack.generated_at);
  const evaluatedAt = timestamp(request.now ?? request.evaluated_at);
  let cooldownSeconds = AS_NEEDED_PROSE_VISION_ACK_COOLDOWN_SECONDS;
  if (request.as_needed_cooldown_seconds !== undefined && request.as_needed_cooldown_seconds !== null) {
    if (typeof request.as_needed_cooldown_seconds !== "number" ||
        !Number.isSafeInteger(request.as_needed_cooldown_seconds) ||
        request.as_needed_cooldown_seconds <= 0) {
      throw new EffectRuntimeRequestError("as_needed_cooldown_seconds must be a positive safe integer");
    }
    cooldownSeconds = request.as_needed_cooldown_seconds;
  }
  const cooldownMicros = BigInt(cooldownSeconds) * 1_000_000n;
  let cooldownActive = false;
  let cooldownExpired = false;
  const outcomes = strings(delta.outcomes);
  const satisfying = strings(delta.satisfying_outcomes);
  const checkpoints = Array.isArray(delta.trigger_checkpoints) ? delta.trigger_checkpoints.map(object) : [];
  const formalObligation = typeof delta.obligation_id === "string" && /^replan-[a-f0-9]{16}$/.test(delta.obligation_id);
  const acceptanceGaps = request.acceptance_gaps.map(object);
  const gaps = acceptanceGaps.map(gap => {
    if (gap.kind === "vision_acceptance_gap" && !visionGapMatchesAgent(gap, ack.agent_id)) return false;
    // The owning state removes these duties after objective adoption or a
    // successor Vision. The ACK closing a stage can have the very timestamp
    // that opens its successor duty.
    if (gap.kind === "goal_objective_review_required" || gap.kind === "vision_successor_required") return false;
    if (gap.kind === "goal_outcome_uncovered") {
      return gap.source === "goal_acceptance_contract" && typeof gap.agent_id === "string" &&
        !!gap.agent_id && ack.agent_id === gap.agent_id &&
        typeof gap.frontier_revision === "string" && BARE_SHA256_PATTERN.test(gap.frontier_revision) &&
        formalObligation &&
        strings(delta.trigger_kinds).includes(gap.kind) &&
        checkpoints.some(checkpoint => checkpoint.kind === gap.kind && checkpoint.frontier_revision === gap.frontier_revision) &&
        outcomes.some(outcome => VISION_OUTCOMES.some(known => known === outcome) && satisfying.includes(outcome));
    }
    if (ACCEPTANCE_HOLD_TRIGGERS.has(String(gap.kind ?? ""))) {
      const currentCheckpoint = checkpoints.some(checkpoint => checkpoint.kind === gap.kind &&
        checkpoint.frontier_revision === gap.frontier_revision);
      const legacyCheckpoint = formalObligation && gap.source === "goal_acceptance_contract" &&
        typeof gap.legacy_frontier_revision === "string" && BARE_SHA256_PATTERN.test(gap.legacy_frontier_revision) &&
        checkpoints.some(checkpoint => checkpoint.kind === gap.kind &&
          checkpoint.frontier_revision === gap.legacy_frontier_revision);
      if (!strings(delta.trigger_kinds).includes(String(gap.kind)) ||
          typeof gap.frontier_revision !== "string" || !gap.frontier_revision ||
          !(currentCheckpoint || legacyCheckpoint) ||
          !outcomes.some(outcome => (outcome === "new_runnable_successor" || outcome === "new_concrete_blocker") &&
            satisfying.includes(outcome))) return false;
      if (currentCheckpoint && formalObligation && gap.source === "goal_acceptance_contract" &&
          BARE_SHA256_PATTERN.test(gap.frontier_revision)) return true;
    }
    const observedAt = timestamp(gap.generated_at ?? (gap.kind === "vision_outcome_checkpoint_required" &&
      gap.source === "recent_completed_advancement_todo" ? gap.completed_at : null));
    if (observedAt === null || acknowledgedAt === null || observedAt > acknowledgedAt) return false;
    if (isProseOnlyAsNeededVisionGap(gap) && evaluatedAt !== null) {
      const elapsedMicros = evaluatedAt - acknowledgedAt;
      if (elapsedMicros >= cooldownMicros) {
        cooldownExpired = true;
        return false;
      }
      cooldownActive = true;
    }
    return true;
  });
  const acknowledged = ack.recorded === true && delta.accepted === true &&
    outcomes.some(outcome => VISION_OUTCOMES.some(known => known === outcome)) &&
    acknowledgedAt !== null && gaps.length > 0 && gaps.every(covered => covered);
  // Intake and waiting-work reviews share a snapshot, not an obligation.
  // An intake receipt covers that snapshot only for its own accepted revision.
  const intake = object(request.held_intake);
  const revision = readDelegationReviewFrontierRevision(INCOMING_DELEGATION_REVIEW_KIND, intake.frontier_revision);
  const heldIntakeReviewed = revision !== null && formalObligation && intake.obligation_id === delta.obligation_id &&
    ack.recorded === true && delta.accepted === true && acknowledgedAt !== null &&
    outcomes.some(outcome => VISION_OUTCOMES.some(known => known === outcome) && satisfying.includes(outcome)) &&
    checkpoints.some(c => c.kind === INCOMING_DELEGATION_REVIEW_KIND && c.frontier_revision === revision);
  const result: JsonObject = {
    acknowledged,
    ...(heldIntakeReviewed ? {held_intake_reviewed: true} : {}),
    ...(cooldownExpired ? {cooldown_expired: true, cooldown_seconds: cooldownSeconds} : {}),
    ...(cooldownActive && !cooldownExpired ? {cooldown_active: true, cooldown_seconds: cooldownSeconds} : {}),
  };
  const observedAt = timestamp(request.unbound_vision_observed_at);
  // Ordinary Vision writes may omit an advancement policy. Apply the bounded
  // recheck here without changing the stored policy or linked-wait semantics.
  if (!acknowledged || acknowledgedAt === null || observedAt === null || !formalObligation ||
      !satisfying.includes("fresh_vision_path_outcome") ||
      satisfying.some(outcome => outcome === "coverage_backed_no_followup" ||
        outcome === "coverage_backed_exploration_exhausted") ||
      !acceptanceGaps.some(gap => gap.kind === "vision_acceptance_gap" &&
        gap.source === "latest_agent_vision" &&
        (gap.advancement_policy == null || gap.advancement_policy === "as_needed"))) {
    return result;
  }
  // Scheduling a lane-specific recheck also requires exact identity on legacy rows.
  if (acceptanceGaps.some(gap => gap.kind === "vision_acceptance_gap" &&
      gap.source === "latest_agent_vision" && gap.agent_id !== ack.agent_id)) {
    return {...result, acknowledged: false};
  }
  const dueAt = acknowledgedAt + VISION_GAP_RECHECK_MICROS;
  if (observedAt < acknowledgedAt || observedAt >= dueAt) return {...result, acknowledged: false};
  // Round up to a millisecond in the schedule; the eligibility check above
  // has microsecond precision.
  const nextDueAt = new Date(Number((dueAt + 999n) / 1000n)).toISOString();
  return {...result, acknowledged: true, recheck_deadline: {
    source: "vision_acceptance_gap", identity: delta.obligation_id, next_due_at: nextDueAt,
    candidate_count: 1,
  }};
}

export function projectReplanWriteback(value: unknown): JsonObject {
  const request = requireJsonObject(value, "work_item.replan_semantics params");
  if (request.operation !== "qualify") return projectReplanSemantics(request);
  if (!Object.hasOwn(request, "progress_source") || Object.hasOwn(request, "observation_delta")) {
    throw new EffectRuntimeRequestError("qualify requires progress_source, not a precomputed observation_delta");
  }
  return projectReplanSemantics({...request, observation_delta: projectProgressDelta(request.progress_source)});
}

export function projectReplanSemantics(value: unknown): JsonObject {
  const request = requireJsonObject(value, "work_item.replan_semantics params");
  if (request.operation === "executor_handoff") return projectExecutorHandoff(request);
  if (request.operation === "lifecycle_source") return lifecycleSource(request);
  if (request.operation === "lifecycle_obligation") {
    const obligation = lifecycleObligation(request);
    if (!obligation) throw new EffectRuntimeRequestError("lifecycle source does not match the admitted obligation");
    return {obligation};
  }
  if (request.operation === "vision_ack") return acknowledgeVisionEvidence(request);
  if (request.operation === "turn_transition") return projectTurnTransition(request);
  if (request.operation === "receipt_bound_obligation") return preserveReceiptBoundObligation(request);
  if (request.operation === "receipt_bound_successor_review") {
    const review = object(request.receipt_review);
    if (review.kind !== "vision_acceptance_gap" &&
        !(review.kind === INCOMING_DELEGATION_REVIEW_KIND && review.trigger_checkpoints !== undefined) &&
        !(review.kind === EXECUTOR_HANDOFF_REPLAN_KIND && review.trigger_checkpoints !== undefined) &&
        !(review.kind === HELD_FRONTIER_BYPASS_KIND && review.trigger_checkpoints !== undefined)) {
      return {obligation: null};
    }
    return preserveReceiptBoundObligation({selected_obligation_id: request.selected_obligation_id,
      agent_id: request.agent_id, receipt_review: review, guard_scoped: true, replay_phase: "open",
      current_obligation: null, transition_candidates: []});
  }
  const obligation = requireJsonObject(request.obligation, "obligation");
  if (request.operation === "receipt_review_source") {
    const triggers = Array.isArray(obligation.triggers) ? obligation.triggers : [];
    const stop = obligation.stop_condition;
    const delegationCheckpoints = packDelegationReviewCheckpoints(triggers);
    const kind = delegationCheckpoints === null ? receiptReviewKind(obligation) : INCOMING_DELEGATION_REVIEW_KIND;
    const blockedRevision = kind === UNCONDITIONED_BLOCKED_BACKLOG ? object(triggers[0]).frontier_revision : null;
    const handoffRevision = kind === EXECUTOR_HANDOFF_REPLAN_KIND ? object(triggers[0]).frontier_revision : null;
    const bypassRevision = kind === HELD_FRONTIER_BYPASS_KIND ? object(triggers[0]).frontier_revision : null;
    const checkpoints = typeof blockedRevision === "string" && readBlockedReviewRevision(blockedRevision)
      ? blockedRevision
      : readHandoffReviewFrontierRevision(kind, handoffRevision)
        ?? readHeldFrontierBypassRevision(kind, bypassRevision)
        ?? delegationCheckpoints;
    // A simple review stores only its kind and complete stop contract. Other
    // mixed, restricted, lifecycle and capability obligations must retain
    // source-specific evidence and discharge rules through their own owners.
    return {review_source: obligation.schema_version === "autonomous_replan_obligation_v0" &&
      obligation.required === true && kind !== null &&
      hasCompleteReceiptTriggers(obligation) &&
      (kind !== INCOMING_DELEGATION_REVIEW_KIND || checkpoints !== null) &&
      (kind !== EXECUTOR_HANDOFF_REPLAN_KIND || checkpoints !== null) &&
      (kind !== HELD_FRONTIER_BYPASS_KIND || checkpoints !== null) &&
      typeof request.agent_id === "string" && request.agent_id.trim() &&
      obligation.agent_id === request.agent_id &&
      obligation.resolution_mode == null && obligation.capability_guard == null &&
      strings(obligation.satisfying_semantic_outcomes).length === 0 &&
      obligation.progress_baseline == null && obligation.progress_window == null &&
      triggers.every(trigger => {
        const row = object(trigger);
        return (row.agent_id == null || row.agent_id === obligation.agent_id) &&
          row.progress_baseline == null && row.progress_window == null;
      }) &&
      typeof stop === "string" && stop.trim() &&
      (checkpoints === null || triggers.length === 1 || stop.length <= 240 || stop === AUTONOMOUS_REPLAN_DEFAULT_STOP_CONDITION)
      ? {kind, stop_condition: stop, ...(checkpoints === null ? {} : {trigger_checkpoints: checkpoints})} : null};
  }
  if (request.operation === "transition_eligibility") {
    return {allowed: !requiresStrideDecision(obligation)};
  }
  const required = requiredSemanticOutcomes(obligation);
  const externalReview = isExternalReview(obligation);
  const context = object(obligation.replan_context);
  const follow = object(context.decision_followthrough);
  const prior = object(follow.periodic_retention);
  const kinds = triggerKinds(obligation);
  const priorIds = kinds.includes("periodic_review_due") ? strings(prior.todo_ids) : [];
  const retentionRule = "Before retaining the same work again, compare closeout, a bounded next step and other runnable work. " +
    "In stride_decision.previous_review cite subsequent work on the same bound Todo when available. Sibling evidence alone is insufficient. " +
    "Keep missing results unknown. Continuing with evidence is allowed.";
  if (request.operation === "requirements") {
    const strideControl = strideControlContract(object(obligation.replan_context), obligation.obligation_id);
    const writeback = writebackProjection(required, externalReview);
    if (required.includes("coverage_backed_no_followup")) {
      writeback.writeback_contract = {...object(writeback.writeback_contract),
        no_followup_requirements: {
          cli_args: ["--progress-result-class", "no_followup", "--progress-coverage-scope-id", "<coverage-scope-id>",
            "--progress-evidence-id", "<evidence-id>",
            "--agent-vision-json", "<file>"],
          vision_fields: {state: "no_followup", "path_delta.outcome": "stop"},
          preserve: ["vision_patch"],
          rule: "Use verified scope coverage and the vision_authoring path_delta fields with evidence_refs. " +
            "Retain the current complete vision_patch: changing durable fields requires outcome=replan and cannot be combined with stop. " +
            "Write back and spend with the original settlement_plan identity, not a later obligation.",
        }};
    }
    const singleTodoStreak = periodicSingleTodoStreak(obligation);
    const streakRule = singleTodoStreak
      ? `Latest ${singleTodoStreak.consecutive_turns} consecutive work Turns across ${singleTodoStreak.review_windows} periodic review windows stayed on ${singleTodoStreak.todo_id}. ` +
        "Use review=true with stride_decision to compare closeout, a bounded split, and due or sibling work before retaining it again. " +
        "Continuing with evidence is allowed."
      : "";
    const offerChoice = request.normal_delivery_allowed === true && onlyPeriodic(obligation) &&
      Boolean(strideControl.reference_context_id);
    if (requiresStrideDecision(obligation)) {
      const contract = object(writeback.writeback_contract);
      writeback.cli_semantic_args = VISION_CLI_ARGS;
      writeback.writeback_contract = {...contract,
        preferred_input: "evidence_linked_vision_path",
        required_fields: [...strings(contract.required_fields).filter(field => field !== "agent_vision.stride_decision"),
          offerChoice ? "agent_vision.periodic_review" : "agent_vision.stride_decision"],
        path_outcomes: [...FRESH_PATH_DISPOSITIONS, "stop"],
        ...(priorIds.length ? {repeat_retention: {todo_ids: priorIds, rule: retentionRule}} : {}),
        ...(singleTodoStreak ? {single_todo_streak: {
          todo_id: singleTodoStreak.todo_id,
          consecutive_turns: singleTodoStreak.consecutive_turns,
          review_windows: singleTodoStreak.review_windows,
          rule: streakRule,
        }} : {}),
        ...(offerChoice ? {
          periodic_review: {reference_context_id: strideControl.reference_context_id,
            reference_obligation_id: obligation.obligation_id, options: [true, false]},
          rule: "Choose once in agent_vision.periodic_review. Copy both reference IDs from stride_control. " +
            (priorIds.length || singleTodoStreak ? "Use review=true for repeat retention or multi-window single-Todo streaks. " : "") +
            "review=false: retain this active Todo with evidence-linked path_delta continue/no_change and omit stride_decision. " +
            "Even with other plan entries, after continue/no_change on this Todo cite its subsequent progress evidence_ref from " +
            "decision_followthrough (ordinary_work.evidence or advanced observations) in path_delta.evidence_refs. " +
            "If uncertain, choose review=true. " +
            "review=true: review now with stride_decision even if retaining the route. Keep all gates and settle this Turn once.",
        } : {
          rule: "This cadence or observed-stall review must record a current evidence-linked stride_decision before any typed progress, successor, blocker or terminal outcome can settle it. " +
            String(contract.rule ?? ""),
        })};
    }
    return {required_any_of: required, planning_guidance: REPLAN_PLANNING_GUIDANCE,
      stride_control: strideControl,
      ...writeback};
  }
  if (request.operation !== "qualify") {
    throw new EffectRuntimeRequestError("replan semantics operation must be requirements or qualify");
  }
  // The native progress owner computes novelty before this outcome kernel.
  // Vision has already passed prepare.
  const observation = object(request.observation_delta);
  const vision = object(request.agent_vision);
  const patch = object(vision.vision_patch);
  const path = object(vision.path_delta);
  const [strideDecision] = normalizeStrideDecision(vision.stride_decision);
  const hasMetaGoal = strideDecision?.meta_goal != null;
  const explore = object(strideDecision?.explore_review);
  const selectedComparison = explore.selected_candidate != null;
  const choice = periodicReviewChoice(vision.periodic_review);
  const retained = request.bound_work_todo_id;
  if (choice && (!onlyPeriodic(obligation) || typeof retained !== "string" || !retained ||
      choice.reference_obligation_id !== obligation.obligation_id ||
      typeof context.context_id !== "string" || !context.context_id ||
      (strideDecision && choice.reference_context_id !== strideDecision.reference_context_id))) {
    throw new EffectRuntimeRequestError("periodic_review requires the current periodic-only Todo guard and review context");
  }
  const continueWork = choice?.review === false;
  const singleTodoStreak = periodicSingleTodoStreak(obligation);
  const streakRequiresReview = continueWork && singleTodoStreak !== null && retained === singleTodoStreak.todo_id;
  const streakRule = singleTodoStreak
    ? `Latest ${singleTodoStreak.consecutive_turns} consecutive work Turns across ${singleTodoStreak.review_windows} periodic review windows stayed on ${singleTodoStreak.todo_id}. ` +
      "Use review=true with stride_decision to compare closeout, a bounded split, and due or sibling work before retaining it again. " +
      "Continuing with evidence is allowed."
    : "";
  const retention = priorIds.length ? retainedVision(vision) : null;
  const repeatedIds = retention && retention.vision_digest === prior.vision_digest
    ? strings(retention.todo_ids).filter(id => priorIds.includes(id)) : [];
  const requiredStrideReview = !continueWork && requiresStrideDecision(obligation);
  const pathOutcome = String(path.outcome ?? "").trim();
  const evidenceLinkedPath = Boolean(String(patch.acceptance_summary ?? "").trim() &&
    (FRESH_PATH_DISPOSITIONS.has(pathOutcome) || pathOutcome === "stop") && strings(path.evidence_refs).length);
  // Vision prepare supplies the canonical lifecycle state. Re-closing a stage
  // can finish its original review, but cannot by itself establish its successor.
  const repeatsClosedStage = vision.state === lifecycle.stage_closed_state &&
    kinds.includes("vision_successor_required");
  const freshPath = !repeatsClosedStage && evidenceLinkedPath && FRESH_PATH_DISPOSITIONS.has(pathOutcome);
  // Only cadence and long-chain reviews rely on retaining useful work.
  // A proposed delta cannot override a known empty lane. Blocked-backlog
  // reviews and evidence-driven replans keep their own settlement rules.
  const emptyAdvancementFrontier = freshPath && request.open_runnable_advancement_count === 0 &&
    kinds.some(kind => kind === "periodic_review_due" || kind === "long_todo_chain");
  const runnableCount = request.open_runnable_advancement_count;
  // Keeping the default Vision must not require relabeling it as active.
  // The runnable binding below establishes Todo eligibility, not the Vision state.
  const continuingVision = vision.state === lifecycle.default_state || vision.state === "active";
  if (continueWork && (strideDecision || !freshPath || request.runnable_bound_todo_id !== retained ||
      typeof runnableCount !== "number" || !Number.isSafeInteger(runnableCount) || runnableCount < 1 ||
      !["continue", "no_change"].includes(pathOutcome) || !continuingVision ||
      !strings(vision.todo_delta).includes("retain:" + retained))) {
    throw new EffectRuntimeRequestError("periodic_review=false requires evidenced continuation of the retained runnable Todo without a stride_decision");
  }
  // Establish the first required baseline against the current evidence. Existing
  // Vision reviews retain their admitted obligation across shared-pool changes.
  const initialVision = freshPath && typeof context.context_id === "string" &&
    kinds.includes("required_agent_vision_missing");
  const requiresCurrentContext = requiredStrideReview || selectedComparison || hasMetaGoal || initialVision;
  // A refinement can change the basis during this very writeback. Both
  // periodic choices need the same current facts, even without a stride.
  const reviewedContext = choice?.reference_context_id ??
    (requiresCurrentContext ? strideDecision?.reference_context_id : undefined);
  const reviewContextChanged = reviewedContext !== undefined && reviewedContext !== context.context_id;
  // Missing provenance is a recoverable review decision, not malformed input.
  const previous = object(follow.previous_decision);
  const replay = object(request.stride_review_evidence);
  const unsupportedRepeat = continueWork && !reviewContextChanged && previous.todo_id === retained &&
    ["continue", "no_change"].includes(String(object(previous.path_delta).outcome)) &&
    (replay.previous_decision_ref !== previous.evidence_ref || replay.continuation_todo_id !== retained ||
     typeof replay.evidence_ref !== "string" || !strings(path.evidence_refs).includes(replay.evidence_ref));
  const independentStride = isLiveStrideDecisionSchema(strideDecision?.schema_version);
  const missingStride = unsupportedRepeat || !continueWork && (freshPath || requiredStrideReview) &&
    (!strideDecision || !independentStride);
  const missingStridePath = (requiredStrideReview && !evidenceLinkedPath) || (hasMetaGoal && !freshPath);
  const staleStride = !!strideDecision &&
    strideDecision.reference_obligation_id !== obligation.obligation_id;
  // A review of the same binding must account for its own followthrough.
  // Adding plan entries cannot transfer that duty to another retained Todo.
  // Explicit route changes and reviews without a work binding keep plan scope.
  const continuingTodo = !continueWork && typeof retained === "string" && retained === previous.todo_id &&
    ["continue", "no_change"].includes(pathOutcome) && priorIds.includes(retained) ? retained : null;
  const observed = strings(prior.observed_todo_ids)
    .filter(id => continuingTodo ? id === continuingTodo : repeatedIds.includes(id));
  const repeatWithoutReview = (continueWork && repeatedIds.length > 0) ||
    (observed.length > 0 && !citesRetainedWork(observed, follow, strideDecision, request.stride_review_evidence));
  // Delegation intake keeps its admitted obligation across shared-pool
  // changes. Check references against exactly one page, never their union.
  const admission = object(context.explore_admission_basis);
  const replayAdmission = !requiresCurrentContext && kinds.includes(INCOMING_DELEGATION_REVIEW_KIND) &&
    !explore.result_pages && admission.revision && explore.revision === admission.revision &&
    explore.revision !== object(context.explore_basis).revision;
  const reviewMismatch = reviewContextChanged
    ? (choice ? "periodic_review" : "Stride decision") +
      " references a different review context. Read the returned context_recovery before retrying the original writeback."
    : strideDecision ? strideReviewMismatch(strideDecision, replayAdmission ? {...context, explore_basis: admission} : context,
        request.stride_review_evidence, vision.todo_delta, continuingTodo) : null;
  let outcomes = strings(observation.delta_kinds);
  if (outcomes.some(value => (CAPABILITY_OUTCOMES as readonly string[]).includes(value))) {
    throw new EffectRuntimeRequestError("capability evidence must be qualified by its owning capability, not generic progress");
  }
  if (outcomes.some(outcome => !KNOWN_OUTCOMES.has(outcome))) {
    throw new EffectRuntimeRequestError("observation_delta contains an unknown typed outcome");
  }
  const identityOutcome = outcomes.some(outcome => PROGRESS_IDENTITY_OUTCOMES.has(outcome));

  const replayed = externalReview && observation.observation_repeated === true;
  const identityWithoutEvidence = externalReview && identityOutcome && !replayed &&
    observation.evidence_novel !== true;
  // A repeated observation contributes no new disposition, regardless of
  // whether the codec named an identity, blocker, successor or terminal exit.
  // Evaluate an independently evidenced Vision path after removing the replay.
  if (replayed) outcomes = [];
  else if (identityWithoutEvidence) outcomes = outcomes.filter(outcome => !PROGRESS_IDENTITY_OUTCOMES.has(outcome));
  // Blocker identity survives a new Turn/work-item binding and refreshed proof.
  // The codec compares the host's coverage ledger as well as its baseline/window.
  const knownBlocker = outcomes.includes("new_concrete_blocker") && observation.blocker_repeated === true;
  if (knownBlocker) outcomes = outcomes.filter(outcome => outcome !== "new_concrete_blocker");
  const inconsistentTerminal = outcomes.includes("coverage_backed_no_followup") &&
    (vision.state !== "no_followup" || path.outcome !== "stop");
  if (inconsistentTerminal) outcomes = outcomes.filter(outcome => outcome !== "coverage_backed_no_followup");
  if (freshPath && !missingStride && !staleStride && !reviewMismatch && !outcomes.includes("fresh_vision_path_outcome")) {
    outcomes.push("fresh_vision_path_outcome");
  }
  if (repeatWithoutReview || streakRequiresReview || repeatsClosedStage || emptyAdvancementFrontier || staleStride || missingStride || reviewMismatch) {
    outcomes = outcomes.filter(outcome => outcome !== "fresh_vision_path_outcome");
  }
  const satisfying = repeatWithoutReview || streakRequiresReview || inconsistentTerminal || ((requiredStrideReview || hasMetaGoal) && (missingStride || missingStridePath || staleStride || reviewMismatch))
    || (selectedComparison && (staleStride || reviewMismatch))
    || unsupportedRepeat || (choice && reviewContextChanged)
    ? [] : outcomes.filter(outcome => required.includes(outcome as SemanticOutcome));
  const emptyFrontierRefused = emptyAdvancementFrontier && !satisfying.length && !inconsistentTerminal;
  const replayRefused = (replayed || knownBlocker) && !satisfying.length && !inconsistentTerminal;
  const identityRefused = identityWithoutEvidence && !satisfying.length && !inconsistentTerminal;
  return {
    schema_version: "replan_semantic_delta_v0", accepted: satisfying.length > 0,
    outcomes, satisfying_outcomes: satisfying, required_any_of: required,
    ...(choice && satisfying.length ? {periodic_review: choice} : {}),
    observation_fingerprint: observation.observation_fingerprint ?? null,
    // The write-time owner already resolved this complete basis. Return it on
    // a same-obligation mismatch instead of asking the consumer to guess a new
    // guard, change its Turn/Todo binding, or retry an unchanged proposal.
    ...(reviewContextChanged && !staleStride && !missingStride && !missingStridePath && !satisfying.length ? {
      context_recovery: {
        received_context_id: reviewedContext,
        replan_context: structuredClone(context),
        stride_control: strideControlContract(context, obligation.obligation_id),
        instruction: "The exact current review basis is available for progressive reading. Read the applicable Goal, acceptance, constraints, " +
          "stride contract and decision-relevant facts; consult evidence and history when needed, without draining the whole file. " +
          "Reassess against those facts before replacing reference_context_id; copying the new id alone is not a review. " +
          "Retry the original writeback with the same Goal, Agent, Turn and replan obligation and its original settlement identity. " +
          "This response grants no new execution or spend authority and commits no writeback. Do not start another Turn or blindly rerun admission. " +
          "If the basis changes again, the writer will reject again and return the then-current context.",
      },
    } : {}),
    reason: satisfying.length ? "writeback changes an outcome accepted by this obligation source"
      : unsupportedRepeat ? "Repeated periodic_review=false requires a subsequent progress evidence_ref for this Todo in path_delta.evidence_refs. Use review=true with stride_decision to reassess without switching tasks."
      : missingStride ? "enabled stride review requires agent_vision.stride_decision with independent axes/reasons and minimum_evidence from the delivered control contract"
      : missingStridePath ? "due stride review requires an evidence-linked Vision path, including a supported terminal stop"
      : staleStride ? "stride decision must reference the admitted replan obligation; reassess against its evidence"
      : reviewMismatch ? reviewMismatch
      : repeatWithoutReview ? retentionRule
      : streakRequiresReview ? streakRule
      : repeatsClosedStage ? "The previous stage is already closed. Establish the next bounded vision or record an evidenced lane disposition."
      : emptyFrontierRefused ? "The current agent has no runnable advancement Todo. Create a runnable successor, record a new concrete blocker, or verify terminal coverage before closing this replan."
      : inconsistentTerminal ? "coverage-backed no-follow-up requires agent_vision.state=no_followup and path_delta.outcome=stop"
      : replayRefused ? (knownBlocker
        ? "replan does not accept a blocker already recorded in its baseline, window or coverage ledger"
        : "external progress review does not accept a typed observation already claimed in the obligation window")
      : identityRefused ? "external progress review accepts a new surface, hypothesis or probe family only with evidence ids absent from the evaluated baseline and every claim in the obligation window"
      : "writeback does not satisfy this obligation's typed outcomes",
    ...(unsupportedRepeat ? {reason_code: "periodic_retention_requires_review"}
      : missingStride && !satisfying.length ? {reason_code: "stride_decision_required"}
      : missingStridePath && !satisfying.length ? {reason_code: "stride_path_evidence_required"}
      : staleStride && !satisfying.length ? {reason_code: "stride_reference_obligation_mismatch"}
      : reviewMismatch && !satisfying.length ? {reason_code: "stride_review_basis_mismatch"}
      : (repeatWithoutReview || streakRequiresReview) ? {reason_code: "periodic_retention_requires_review"}
      : emptyFrontierRefused ? {reason_code: "replan_empty_frontier_requires_actionable_transition"}
      : inconsistentTerminal ? {reason_code: "no_followup_vision_path_inconsistent"}
      : replayRefused ? {reason_code: "progress_observation_replayed"}
      : identityRefused ? {reason_code: "progress_identity_without_new_evidence"} : {}),
  };
}
