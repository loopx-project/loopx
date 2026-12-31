/** Supporting outcomes retain planning requirements; existing acceptance owns
 * verification. Refinement cannot rewrite root intent, grant work or attest success. */
import {isDeepStrictEqual} from "node:util";
import type {JsonObject} from "../effect_program.ts";
import {AuthorityStoreProtocolError, canonicalAuthorityObject, canonicalAuthoritySha256} from "../coordination/authority_store_codec.ts";
import {indexCoordinationProjectionTodos} from "../coordination/coordination_projection.ts";
import {readGoalAcceptanceLifecycle, sameExactGoalRef, parseWireExactGoalRef, type WireExactGoalRef} from "./acceptance_lifecycle.ts";

import {decodeOutcomeRecords, encodeOutcomeRecords, OUTCOME_RECORDS_SCHEMA} from "./outcome_records.ts";

import {BARE_SHA256_PATTERN} from "../content_digest.ts";
import {goalAcceptanceTodoDigest} from "./acceptance_work_basis.ts";
import {projectRelations, todoRef} from "../work_items/planning_relations.ts";
import {evaluateTodoResumeConditions, normalizeTodoResumeWhen, todoResumeDependencyId,
  TODO_RESUME_EVALUATION_REQUEST_SCHEMA_VERSION, TODO_RESUME_NORMALIZE_REQUEST_SCHEMA_VERSION} from "../todos/resume_condition.ts";
import {appendTodoExploreReferences} from "../todos/work_requirements.ts";

export const GOAL_OUTCOMES_SCHEMA = "loopx_goal_outcomes_v0";
export const OUTCOME_CONTEXT_NAVIGATION_SCHEMA = "outcome_context_navigation_v1";
interface Requirement extends JsonObject {id: string; description: string}
interface ReviewItem extends JsonObject {id: string; conclusion: "met" | "unmet" | "uncertain"; evidence_refs: string[]; note: string; basis_digest?: string; recorded_for_agent_id?: string}
interface OutcomeReview extends JsonObject {basis_digest: string; items: ReviewItem[]}
interface Outcome extends JsonObject {
  id: string; owner_agent_id: string; declaration_owner_agent_id?: string; objective: string; revision: number;
  requirements: Requirement[]; todo_ids: string[];
  sources: {ref: string; summary: string}[];
  review?: OutcomeReview;
}
interface OutcomeState extends JsonObject {
  schema_version: typeof GOAL_OUTCOMES_SCHEMA | typeof OUTCOME_RECORDS_SCHEMA; goal_id: string;
  goal_ref: WireExactGoalRef | null; revision: number; outcomes: Outcome[];
}
/** Only fixed rule text, validator-owned labels and measured byte counts belong in public detail.
 * Caller values and arbitrary provider/IO errors must never use this marker. */
export class GoalOutcomeValidationError extends AuthorityStoreProtocolError {}

const OPAQUE_ID_MAX = 128;
const OPAQUE_ID_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_.:@-]*$/;
const OPAQUE_ID_HINT = "ASCII letters/digits and . _ : @ -, no '/' paths or spaces";

function requireValue(condition: unknown, reason: string): asserts condition {
  if (!condition) throw new GoalOutcomeValidationError(reason);
}
function describeTextFailure(value: unknown, max: number): string {
  if (typeof value !== "string") {
    const kind = Array.isArray(value) ? "array" : value === null ? "null" : typeof value;
    return `expected string, got ${kind}; max ${max} UTF-16 code units`;
  }
  if (value.length === 0) return `must not be empty; max ${max} UTF-16 code units`;
  if (value.includes("\0")) return `NUL characters are not allowed; max ${max} UTF-16 code units`;
  if (value !== value.trim()) return `no leading/trailing whitespace; max ${max} UTF-16 code units`;
  return `got ${value.length} UTF-16 code units, max ${max}`;
}
function text(value: unknown, label: string, max = 512): string {
  if (typeof value !== "string" || value !== value.trim() || !value || value.length > max || value.includes("\0")) {
    throw new GoalOutcomeValidationError(`${label} must be bounded nonempty text (${describeTextFailure(value, max)})`);
  }
  return value;
}
export function isGoalOutcomeIdentifier(value: unknown): value is string {
  return typeof value === "string" && value.length <= OPAQUE_ID_MAX && value === value.trim()
    && OPAQUE_ID_PATTERN.test(value);
}
function id(value: unknown, label: string): string {
  if (typeof value !== "string" || value !== value.trim() || !value || value.length > OPAQUE_ID_MAX || value.includes("\0")) {
    const textDetail = describeTextFailure(value, OPAQUE_ID_MAX);
    const idNote = typeof value === "string" && value.length > OPAQUE_ID_MAX
      ? `; must also be an opaque identifier (${OPAQUE_ID_HINT})`
      : "";
    throw new GoalOutcomeValidationError(`${label} must be bounded nonempty text (${textDetail})${idNote}`);
  }
  requireValue(isGoalOutcomeIdentifier(value), `${label} must be an opaque identifier (${OPAQUE_ID_HINT})`);
  return value;
}
function keys(row: JsonObject, required: string[], optional: string[] = []): void {
  const allowed = [...required, ...optional];
  const missing = required.filter(key => !Object.hasOwn(row, key));
  const unsupportedCount = Object.keys(row).filter(key => !allowed.includes(key)).length;
  if (missing.length > 0 || unsupportedCount > 0) {
    const details = [
      ...(missing.length > 0 ? [`missing: ${missing.join(", ")}`] : []),
      ...(unsupportedCount > 0 ? [`unsupported field count: ${unsupportedCount}`] : []),
      `allowed: ${allowed.join(", ")}`,
    ];
    throw new GoalOutcomeValidationError(`outcome fields are missing or unsupported (${details.join("; ")})`);
  }
}
function list(value: unknown, label: string, max: number): unknown[] {
  if (!Array.isArray(value)) {
    throw new GoalOutcomeValidationError(`${label} must be an array (max ${max} items)`);
  }
  requireValue(value.length <= max, `${label} exceeds its supported capacity (got ${value.length} items, max ${max})`);
  return value;
}
function unique(values: string[], label: string): void {requireValue(new Set(values).size === values.length, `${label} contains duplicate ids`);}
function requirements(value: unknown, max = 32): Requirement[] {
  const result = list(value, "requirements", max).map(value => {
    const row = canonicalAuthorityObject(value, "requirement"); keys(row, ["id", "description"]);
    // Goal creation accepts 1,000 Unicode code points (up to 2,000 UTF-16
    // units). Keep that reviewed text intact; operation/page byte limits still hold.
    return {id: id(row.id, "requirement id"), description: text(row.description, "requirement description", 2000)};
  });
  unique(result.map(row => row.id), "requirements"); return result;
}
function revision(value: unknown): number {
  requireValue(Number.isSafeInteger(value) && Number(value) > 0, "outcome revision is invalid"); return Number(value);
}
function source(value: unknown): {ref: string; summary: string} {
  const row = canonicalAuthorityObject(value, "outcome source"); keys(row, ["ref", "summary"]);
  return {ref: id(row.ref, "source ref"), summary: text(row.summary, "source summary")};
}
function reviewItems(value: unknown, max = 32, storage?: "legacy" | "records"): ReviewItem[] {
  const items = list(value, "review items", max).map(value => {
    const row = canonicalAuthorityObject(value, "Agent review");
    const storedFields = storage === "records" ? ["recorded_for_agent_id", "basis_digest"] : ["recorded_for_agent_id"];
    keys(row, ["id", "conclusion", "evidence_refs", "note"], storage ? storedFields : []);
    requireValue(row.basis_digest === undefined || typeof row.basis_digest === "string" && BARE_SHA256_PATTERN.test(row.basis_digest), "review basis digest is invalid");
    requireValue(["met", "unmet", "uncertain"].includes(String(row.conclusion)), "review conclusion must be met, unmet or uncertain");
    const evidence = list(row.evidence_refs, "review evidence", 8).map(ref => text(ref, "evidence reference", 1024));
    requireValue(row.conclusion !== "met" || evidence.length > 0, "a met self-assessment requires evidence references");
    return {...(row.recorded_for_agent_id === undefined ? {} : {recorded_for_agent_id: id(row.recorded_for_agent_id, "review Agent")}), id: id(row.id, "review requirement"), conclusion: row.conclusion as ReviewItem["conclusion"], evidence_refs: evidence, note: text(row.note, "review reasoning"), ...(row.basis_digest === undefined ? {} : {basis_digest: String(row.basis_digest)})};
  });
  unique(items.map(row => row.id), "review items"); return items;
}
function isAdvancementClass(taskClass: unknown): boolean {
  return taskClass == null || taskClass === "advancement_task";
}
function reviewBasis(outcome: Outcome, work: ReadonlyMap<string, JsonObject>): string {
  return canonicalAuthoritySha256({objective: outcome.objective, requirements: outcome.requirements,
    work: outcome.todo_ids.map(key => ({todo_id: key, digest: work.has(key) ? goalAcceptanceTodoDigest(work.get(key)!) : null}))});
}
function readState(head: JsonObject, goalId: string): OutcomeState | null {
  if (head.goal_outcomes === undefined) return null;
  const raw = canonicalAuthorityObject(head.goal_outcomes, "Goal outcomes");
  const records = raw.schema_version === OUTCOME_RECORDS_SCHEMA;
  const row = records ? decodeOutcomeRecords(raw) : raw;
  const capacity = (legacy: number) => records ? Number.MAX_SAFE_INTEGER : legacy;
  keys(row, ["schema_version", "goal_id", "goal_ref", "revision", "outcomes"]);
  requireValue((row.schema_version === GOAL_OUTCOMES_SCHEMA || records) && row.goal_id === goalId, "outcome source Goal mismatch");
  const goalRef = row.goal_ref === null ? null : parseWireExactGoalRef(row.goal_ref, "outcome Goal ref");
  requireValue(goalRef === null || goalRef.goal_id === goalId, "outcome lifetime Goal mismatch");
  const outcomes = list(row.outcomes, "outcomes", capacity(24)).map(value => {
    const o = canonicalAuthorityObject(value, "outcome");
    keys(o, ["id", "owner_agent_id", "objective", "revision", "requirements", "todo_ids", "sources"], ["review", "declaration_owner_agent_id"]);
    let review: OutcomeReview | undefined;
    if (o.review !== undefined) {
      const row = canonicalAuthorityObject(o.review, "outcome review"); keys(row, ["basis_digest", "items"]);
      requireValue(typeof row.basis_digest === "string" && BARE_SHA256_PATTERN.test(row.basis_digest), "review basis digest is invalid");
      review = {basis_digest: row.basis_digest, items: reviewItems(row.items, capacity(32), records ? "records" : "legacy")};
    }
    const todoIds = list(o.todo_ids, "outcome work", capacity(64)).map(v => id(v, "Todo id")); unique(todoIds, "outcome work");
    const sources = list(o.sources, "outcome sources", capacity(64)).map(source); unique(sources.map(s => s.ref), "sources");
    const reqs = requirements(o.requirements, capacity(32)); requireValue(reqs.length && sources.length, "outcome requirements and source are required");
    return {...(o.declaration_owner_agent_id === undefined ? {} : {declaration_owner_agent_id: id(o.declaration_owner_agent_id, "declaration Agent")}),
      id: id(o.id, "outcome id"), owner_agent_id: id(o.owner_agent_id, "outcome Agent"), objective: text(o.objective, "outcome objective", 1024),
      revision: revision(o.revision), requirements: reqs, todo_ids: todoIds, sources, ...(review ? {review} : {})};
  });
  unique(outcomes.map(o => o.id), "outcomes");
  return {schema_version: records ? OUTCOME_RECORDS_SCHEMA : GOAL_OUTCOMES_SCHEMA, goal_id: goalId, goal_ref: goalRef, revision: revision(row.revision), outcomes};
}

/** The existing lifecycle owner calls this only while binding a legacy source.
 * Keep its declarations intact; a successor must never adopt a predecessor's
 * outcomes merely because it reuses the same Goal alias. No receipt is changed. */
export function bindGoalOutcomesStateOwner(head: JsonObject, goalId: string, goalRef: WireExactGoalRef): OutcomeState | null {
  const previous = readState(head, goalId);
  requireValue(readGoalAcceptanceLifecycle(head, goalId) === null, "outcome source already has a Goal lifetime");
  const exact = parseWireExactGoalRef(goalRef, "outcome Goal ref");
  requireValue(exact.goal_id === goalId, "outcome lifetime Goal mismatch");
  requireValue(!previous || previous.goal_ref === null || sameExactGoalRef(previous.goal_ref, exact),
    "outcome Goal lifetime changed; reconcile retained declarations");
  return previous === null ? null : {...previous, goal_ref: exact};
}

/** Physical record pages are selected only by an explicit refinement. Reads and
 * installation never migrate a source. Other writers preserve its selected format. */
export function serializeGoalOutcomes(state: OutcomeState): JsonObject {
  return state.schema_version === OUTCOME_RECORDS_SCHEMA ? encodeOutcomeRecords(state) : state;
}

/** Legacy v0 retains its original independently bounded envelopes. */
function outcomeBytes(state: OutcomeState): {declaration: number; review: number} {
  const declaration = {...state, outcomes: state.outcomes.map(({review: _review, ...outcome}) => outcome)};
  const declarationBytes = Buffer.byteLength(JSON.stringify(declaration), "utf8");
  return {declaration: declarationBytes, review: Buffer.byteLength(JSON.stringify(state), "utf8") - declarationBytes};
}

export function refineGoalOutcome(head: JsonObject, goalId: string, goalRef: WireExactGoalRef | null,
  actor: string | null, value: unknown, reviewedWorkUpdate?: unknown): OutcomeState {
  let previous = readState(head, goalId);
  const lifecycle = readGoalAcceptanceLifecycle(head, goalId);
  requireValue(!lifecycle || lifecycle.state === "active" && goalRef && sameExactGoalRef(lifecycle.goal_ref, goalRef), "outcome Goal lifetime is unavailable or changed");
  if (previous && canonicalAuthoritySha256(previous.goal_ref) !== canonicalAuthoritySha256(goalRef)) {
    if (previous.goal_ref === null && lifecycle === null && goalRef !== null) {
      previous = bindGoalOutcomesStateOwner(head, goalId, goalRef);
    } else {
      // Only a completed canonical lifetime transition permits fresh state.
      // Old exact operation receipts remain with the authority journal, and
      // new declarations cannot silently inherit the retired requirements.
      requireValue(lifecycle !== null && previous.goal_ref !== null && goalRef !== null,
        "outcome Goal lifetime changed; reconcile retained declarations");
      previous = null;
    }
  }
  const patch = canonicalAuthorityObject(value, "outcome refinement");
  keys(patch, ["outcome_id"], ["source", "owner_agent_id", "objective", "requirements", "todo_ids", "review", "review_patch", "storage_format", "withdraw_requirements"]);
  requireValue(patch.storage_format === undefined || patch.storage_format === "records", "unsupported outcome storage format");
  const records = previous?.schema_version === OUTCOME_RECORDS_SCHEMA || patch.storage_format === "records";
  requireValue(patch.review_patch === undefined || records && patch.review === undefined, "review_patch requires record storage and cannot accompany a complete review");
  requireValue(!records || Buffer.byteLength(JSON.stringify(patch), "utf8") <= 131072, "outcome refinement capacity exceeded: limit 131072 UTF-8 bytes per operation; split additions or use review_patch for named requirements");
  requireValue(reviewedWorkUpdate === undefined || patch.review !== undefined || patch.review_patch !== undefined,
    "a reviewed work update requires a newly authored review");
  const outcomeId = id(patch.outcome_id, "outcome id");
  const old = previous?.outcomes.find(o => o.id === outcomeId);
  const owner = id(patch.owner_agent_id === undefined ? old?.owner_agent_id : patch.owner_agent_id, "outcome Agent");
  requireValue(actor === null || actor === owner, "Agents can refine only their own outcomes");
  const objective = text(patch.objective === undefined ? old?.objective : patch.objective, "outcome objective", 1024);
  requireValue(!old || old.owner_agent_id === owner && old.objective === objective, "refinement cannot replace the original outcome objective or owner");
  const todos = indexCoordinationProjectionTodos(head, goalId).todos;
  const links = list(patch.todo_ids === undefined ? [] : patch.todo_ids, "outcome work", 64).map(v => id(v, "Todo id")); unique(links, "outcome work");
  for (const key of links) {
    const todo = todos.get(key);
    requireValue(todo && todo.role === "agent" && isAdvancementClass(todo.task_class), "outcomes link existing Agent advancement Todos only");
    requireValue(actor === null || !todo.claimed_by || todo.claimed_by === actor, "an Agent cannot attach another Agent's claimed work");
  }
  const reqs = new Map((old?.requirements ?? []).map(row => [row.id, row]));
  const additions = requirements(patch.requirements === undefined ? [] : patch.requirements);
  const declaresRequirements = !old || additions.some(row => !reqs.has(row.id));
  for (const row of additions) {
    requireValue(!reqs.has(row.id) || reqs.get(row.id)!.description === row.description, "an existing requirement cannot be overwritten; reconcile conflicting intent explicitly");
    reqs.set(row.id, row);
  }
  if (patch.withdraw_requirements !== undefined) {
    requireValue(actor === null && old && patch.source !== undefined,
      "withdrawing a requirement needs an existing outcome, local owner and correction source");
    requireValue(Object.keys(patch).every(key => ["outcome_id", "source", "withdraw_requirements"].includes(key)),
      "withdrawal must be a separate owner correction");
    const withdrawn = list(patch.withdraw_requirements, "withdrawn requirements", 32)
      .map(value => id(value, "withdrawn requirement"));
    unique(withdrawn, "withdrawn requirements");
    requireValue(withdrawn.length > 0 && withdrawn.length < reqs.size && withdrawn.every(key => reqs.has(key)),
      "name existing requirements and retain at least one requirement");
    for (const key of withdrawn) reqs.delete(key);
  }
  const sources = new Map((old?.sources ?? []).map(row => [row.ref, row]));
  // Declaration origins survive progress reviews. Operation receipts and the
  // review's evidence references retain the new observation, not another origin.
  const origin = Object.hasOwn(patch, "source") ? source(patch.source) : null;
  requireValue(origin !== null || !declaresRequirements, "new outcomes or requirements require source provenance; review evidence belongs in review.evidence_refs");
  if (origin !== null) {
    requireValue(!sources.has(origin.ref) || sources.get(origin.ref)!.summary === origin.summary, "source reference already identifies another refinement");
    requireValue(records || sources.has(origin.ref) || sources.size < 64,
      "outcome source capacity reached; review/work updates may omit source and retain evidence in review.evidence_refs; new declarations still require provenance");
    sources.set(origin.ref, origin);
  }
  const outcome: Outcome = {id: outcomeId, owner_agent_id: owner, objective, revision: (old?.revision ?? 0) + 1,
    ...(old?.declaration_owner_agent_id === undefined ? {} : {declaration_owner_agent_id: old.declaration_owner_agent_id}),
    requirements: [...reqs.values()], todo_ids: [...new Set([...(old?.todo_ids ?? []), ...links])], sources: [...sources.values()],
    ...(old?.review ? {review: old.review} : {})};
  if (patch.withdraw_requirements !== undefined && outcome.review) {
    outcome.review = {...outcome.review, items: outcome.review.items.filter(item => reqs.has(item.id))};
  }
  let reviewedTodos = todos;
  if (reviewedWorkUpdate !== undefined) {
    // The host transports only the explicit same-batch additive effect. Hash
    // its exact prospective work state, never bless a later arbitrary head.
    // Until the Todo owner commits that effect this review remains stale.
    const update = canonicalAuthorityObject(reviewedWorkUpdate, "reviewed work update");
    keys(update, ["todo_id", "append_explore_result_node_refs"]);
    const todoId = id(update.todo_id, "reviewed Todo id"), todo = todos.get(todoId);
    requireValue(actor !== null && todo && todo.role === "agent" && todo.claimed_by === actor,
      "reviewed work must be the caller's Todo");
    requireValue(Array.isArray(update.append_explore_result_node_refs) && update.append_explore_result_node_refs.length === 1,
      "reviewed work must name exactly one additive result link");
    const prospectiveTodo = {...todo, ...appendTodoExploreReferences(todo, update.append_explore_result_node_refs)};
    // A batch may review another outcome while delivering this Todo's result.
    // Validate the complete intent first; only linked work enters this basis.
    if (outcome.todo_ids.includes(todoId)) reviewedTodos = new Map(todos).set(todoId, prospectiveTodo);
  }
  // Historical items without attribution belong to the original declaration's lane.
  // An operator may also record a review for an Agent, so this is not an authorship claim.
  const attributed = (items: ReviewItem[]): ReviewItem[] => outcome.declaration_owner_agent_id === undefined
    ? items : items.map(item => ({...item, recorded_for_agent_id: owner}));
  if (patch.review !== undefined) {
    const items = reviewItems(patch.review, records ? Number.MAX_SAFE_INTEGER : 32);
    requireValue(items.length === outcome.requirements.length && items.every(row => reqs.has(row.id)), "review must address every retained requirement exactly once");
    outcome.review = {basis_digest: reviewBasis(outcome, reviewedTodos), items: attributed(items)};
  }
  if (patch.review_patch !== undefined) {
    const items = reviewItems(patch.review_patch);
    requireValue(items.length > 0 && items.every(item => reqs.has(item.id)), "review_patch must name existing requirements");
    const basis = reviewBasis(outcome, reviewedTodos);
    const retained = new Map((old?.review?.items ?? []).map(item => [item.id,
      {...item, basis_digest: item.basis_digest ?? old!.review!.basis_digest}]));
    for (const item of attributed(items)) retained.set(item.id, {...item, basis_digest: basis});
    outcome.review = {basis_digest: basis, items: [...retained.values()]};
  }
  // A fresh operation may repeat an already retained declaration. Compare
  // the validated content, preserving explicit reviews and format changes.
  if (previous && old && patch.review === undefined && patch.review_patch === undefined &&
      records === (previous.schema_version === OUTCOME_RECORDS_SCHEMA) &&
      isDeepStrictEqual({...outcome, revision: old.revision}, old)) return previous;
  // Refinement changes one outcome, not the positions of unrelated requirements
  // in canonical snapshots and their derived full/delta context.
  const outcomes = previous?.outcomes.map(row => row.id === outcomeId ? outcome : row) ?? [];
  if (!old) outcomes.push(outcome);
  const state: OutcomeState = {schema_version: records ? OUTCOME_RECORDS_SCHEMA : GOAL_OUTCOMES_SCHEMA, goal_id: goalId, goal_ref: goalRef, revision: (previous?.revision ?? 0) + 1, outcomes};
  // Preserve declaration/review limits; diagnostics count the failing
  // envelope, not the combined snapshot or an individual outcome/source list.
  const candidate = records ? {declaration: 0, review: 0} : outcomeBytes(state);
  if (!records && (candidate.declaration > 131072 || candidate.review > 131072)) {
    const retained = previous === null ? {declaration: 0, review: 0} : outcomeBytes(previous);
    const budget = candidate.declaration > 131072 ? "declaration" : "review";
    const recovery = budget === "review"
      ? "Compact only proposed review notes/evidence references without losing conclusions or provenance; keep full evidence in its owning material. "
      : "Preserve retained requirements/origins; keep supporting detail in its owning material. Shortening reviews cannot reduce this declaration budget. ";
    throw new GoalOutcomeValidationError(
      `outcome ${budget} capacity exceeded: candidate ${candidate[budget]} UTF-8 bytes, retained ${retained[budget]}, limit 131072; ` +
      "this budget covers all outcomes in the Goal, not the source count; declaration and review budgets are independent. " + recovery +
      "Do not remove requirements/origins or create a replacement outcome to bypass the limit. For lossless record storage, retry a freshly prepared refinement with storage_format: records; recover ambiguous operations unchanged before preparing a different request.");
  }
  return readState({...head, goal_outcomes: serializeGoalOutcomes(state)}, goalId)!;
}

function currentOutcomeLifetime(head: JsonObject, goalId: string, state: OutcomeState): boolean {
  const lifecycle = readGoalAcceptanceLifecycle(head, goalId);
  return lifecycle === null ? state.goal_ref === null
    : lifecycle.state === "active" && state.goal_ref !== null && sameExactGoalRef(lifecycle.goal_ref, state.goal_ref);
}

/** Only explicit replacement carries planning coverage. Keep the old work as
 * history. Executable bindings and evidence remain scoped to their original IDs. */
export function linkReplacementWork(head: JsonObject, goalId: string, actor: string,
  predecessorId: string, successors: readonly string[]) {
  const state = readState(head, goalId);
  if (!state || !currentOutcomeLifetime(head, goalId, state)) return null;
  const sources = state.outcomes.filter(o => o.todo_ids.includes(predecessorId));
  if (sources.length !== 1 || sources[0].owner_agent_id !== actor) return null;
  const work = indexCoordinationProjectionTodos(head, goalId).todos;
  const previous = work.get(predecessorId);
  if (previous?.role !== "agent" || !isAdvancementClass(previous.task_class) ||
      (previous.claimed_by && previous.claimed_by !== actor)) return null;
  const linked = new Set(state.outcomes.flatMap(o => o.todo_ids));
  const todo_ids = successors.filter(id => {
    const item = work.get(id);
    return !linked.has(id) && item?.role === "agent" && isAdvancementClass(item.task_class)
      && item.archive_state === "active" && item.status !== "done" && !item.done
      && (!item.claimed_by || item.claimed_by === actor);
  });
  if (!todo_ids.length) return null;
  const refinement = {outcome_id: sources[0].id, todo_ids};
  const next = refineGoalOutcome(head, goalId, state.goal_ref, actor, refinement);
  return {goal_outcomes: serializeGoalOutcomes(next), refinement};
}

/** Only the trusted owner adapter can transfer explicitly selected orphaned outcomes.
 * Source and destination registration are current host observations. All rows share
 * one provider CAS. Refinement, independent verification and work ownership stay separate. */
export function handoffGoalOutcomes(head: JsonObject, goalId: string, goalRef: WireExactGoalRef | null,
  document: unknown, registeredAgents: unknown): OutcomeState {
  const previous = readState(head, goalId);
  requireValue(previous && canonicalAuthoritySha256(previous.goal_ref) === canonicalAuthoritySha256(goalRef),
    "outcome Goal lifetime is unavailable or changed");
  const transfer = canonicalAuthorityObject(document, "outcome handoff");
  keys(transfer, ["from_agent_id", "to_agent_id", "outcomes"]);
  const from = id(transfer.from_agent_id, "previous Agent"), to = id(transfer.to_agent_id, "receiving Agent");
  requireValue(Array.isArray(registeredAgents) && registeredAgents.every(agent => typeof agent === "string")
    && !registeredAgents.includes(from) && registeredAgents.includes(to),
    "handoff requires a retired source and registered receiver in this Goal");
  const selected = new Map<string, number>();
  for (const value of list(transfer.outcomes, "selected outcomes", 64)) {
    const row = canonicalAuthorityObject(value, "selected outcome");
    keys(row, ["id", "revision"]);
    const key = id(row.id, "outcome id");
    requireValue(!selected.has(key), "selected outcomes contain duplicates");
    selected.set(key, revision(row.revision));
  }
  requireValue(selected.size > 0, "select at least one outcome");
  const outcomes = previous.outcomes.map(outcome => {
    if (!selected.has(outcome.id)) return outcome;
    requireValue(outcome.owner_agent_id === from && outcome.revision === selected.get(outcome.id),
      "selected outcome owner or revision changed");
    selected.delete(outcome.id);
    return {...outcome, owner_agent_id: to, declaration_owner_agent_id: outcome.declaration_owner_agent_id ?? from,
      revision: outcome.revision + 1};
  });
  requireValue(selected.size === 0, "selected outcome missing from this Goal");
  const state = {...previous, revision: previous.revision + 1, outcomes};
  if (state.schema_version !== OUTCOME_RECORDS_SCHEMA) {
    const bytes = outcomeBytes(state);
    requireValue(bytes.declaration <= 131072 && bytes.review <= 131072, "handoff exceeds legacy storage capacity; migrate to record storage first");
  }
  return state;
}

/** Resolve check authoring from one current requirement source. Review/source
 * bookkeeping does not invalidate an otherwise unchanged prepared check. */
export function goalOutcomeCheckBasis(head: JsonObject, goalId: string, outcomeId: unknown): JsonObject {
  const state = readState(head, goalId), lifecycle = readGoalAcceptanceLifecycle(head, goalId);
  requireValue(state && (lifecycle === null ? state.goal_ref === null
    : lifecycle.state === "active" && state.goal_ref !== null && sameExactGoalRef(lifecycle.goal_ref, state.goal_ref)),
    "check source outcome lifetime is unavailable or changed");
  const outcome = state.outcomes.find(o => o.id === id(outcomeId, "outcome id"));
  requireValue(outcome, "check source outcome does not exist");
  return {outcome_id: outcome.id, objective: outcome.objective, requirements: outcome.requirements, todo_ids: outcome.todo_ids};
}

/** Only Todo-backed conditions can be observed from this authority snapshot. */
function waitingForTodoDependency(todo: JsonObject, work: ReadonlyMap<string, JsonObject>): boolean {
  const dependencyId = todoResumeDependencyId(todo.resume_when);
  if (!dependencyId) return false;
  const target = work.get(dependencyId);
  const result = evaluateTodoResumeConditions({schema_version: TODO_RESUME_EVALUATION_REQUEST_SCHEMA_VERSION,
    items: [todo], source_items: target ? [target] : [], kinds: ["todo_done", "monitor_changed"]});
  const [row] = result.conditions as {condition: JsonObject}[];
  return row.condition.satisfied !== true;
}

function waitingWithoutSuccessor(todo: JsonObject, work: ReadonlyMap<string, JsonObject>,
  waiting: (row: JsonObject) => boolean): boolean {
  if (todo.status !== "open" || !isAdvancementClass(todo.task_class) || !waiting(todo)) return false;
  const successors = Array.isArray(todo.successor_todo_ids) ? todo.successor_todo_ids : [];
  return !successors.some(id => {
    const next = work.get(id);
    return next && next !== todo && next.role === "agent" && next.status === "open" && isAdvancementClass(next.task_class)
      && !waiting(next);
  });
}

// A check run's timestamp and operation ID change on every retry. Only
// include evidence for this criterion and any intervening verified recovery.
function checkpointResult(result: JsonObject, regressions: JsonObject | undefined): JsonObject {
  const id = String(result.criterion_id);
  const oracle = result.oracle_evidence as JsonObject | undefined;
  return {...result,
    ...(regressions && Object.hasOwn(regressions, id) ? {regression_ref: regressions[id]} : {}),
    ...(oracle ? {oracle_evidence: Object.fromEntries(Object.entries(oracle).filter(([key]) => key !== "checked_at"))} : {})};
}

// Only waiting work binds its evidence and reason to the scope ACK. Evidence
// is opaque here; the review decides whether the new information changes work.
function waitEvidence(todo: JsonObject): JsonObject {
  return todo.evidence || todo.reason
    ? {wait_evidence_digest: canonicalAuthoritySha256({evidence: todo.evidence ?? null, reason: todo.reason ?? null})}
    : {};
}

/** Join rollout-backed PR readiness only after the full Agent Todo read. The
 * authority snapshot alone has no merge evidence. A view filter must never
 * hide an eligible successor and manufacture a coverage gap. */
export function observeOutcomePrWaits(acceptance: JsonObject, items: JsonObject[]): JsonObject {
  const declaration = acceptance.outcome_requirements as JsonObject | undefined;
  if (declaration?.current_lifetime !== true) return acceptance;
  const pending = new Set(items.filter(todo => todo.archive_state !== "archive" && todo.resume_ready === false &&
    (todo.resume_condition as JsonObject | undefined)?.kind === "pr_merged").map(todo => todo.todo_id));
  if (!pending.size) return acceptance;
  const byId = new Map(items.filter(todo => todo.archive_state !== "archive").map(todo => [String(todo.todo_id), todo]));
  const waiting = (row: JsonObject) => row.resume_ready === false || (row.goal_acceptance_guard as JsonObject | undefined)?.allowed === false;
  let changed = false;
  const outcomes = (declaration.outcomes as JsonObject[]).map(outcome => ({...outcome,
    work: (outcome.work as JsonObject[]).map(row => {
      const todo = byId.get(String(row.todo_id));
      if (!todo || row.waiting_without_successor || todo.resume_ready !== false) return row;
      const conditionalSuccessor = todoResumeDependencyId(todo.resume_when) && Array.isArray(todo.successor_todo_ids)
        && todo.successor_todo_ids.some(id => pending.has(id));
      if ((!pending.has(todo.todo_id) && !conditionalSuccessor) || !waitingWithoutSuccessor(todo, byId, waiting)) return row;
      changed = true;
      return {...row, waiting_without_successor: true, ...waitEvidence(todo)};
    })}));
  return changed ? {...acceptance, outcome_requirements: observeOutcomeRequirements({...declaration, outcomes}, acceptance)} : acceptance;
}

/** Only the existing acceptance projection supplies check results. A matched
 * description alone is not evidence; work coverage and freshness also matter. */
export function projectGoalOutcomes(head: JsonObject, goalId: string, acceptance: JsonObject, registeredAgents?: unknown): JsonObject | null {
  const state = readState(head, goalId); if (!state) return null;
  const current = currentOutcomeLifetime(head, goalId, state);
  // A receipt replay may lack a roster, and a later Goal lifetime has a different
  // roster. Neither observation can establish that an outcome owner is missing.
  const roster = current && Array.isArray(registeredAgents) && registeredAgents.every(agent => typeof agent === "string")
    ? new Set(registeredAgents) : null;
  const work = indexCoordinationProjectionTodos(head, goalId).todos;
  const waiting = (row: JsonObject) => waitingForTodoDependency(row, work);
  return observeOutcomeRequirements({schema_version: GOAL_OUTCOMES_SCHEMA, revision: state.revision, current_lifetime: current,
    ...(roster && state.outcomes.some(outcome => !roster.has(outcome.owner_agent_id)) ? {handoff_receivers: [...roster]} : {}),
    outcomes: state.outcomes.map(o => {
      const basis = reviewBasis(o, work);
      return {...o,
      ...(roster && !roster.has(o.owner_agent_id) ? {owner_registration_missing: true} : {}),
      ...(o.review ? {review: {...o.review, items: o.review.items.map(item => ({...item,
        ...(o.declaration_owner_agent_id ? {recorded_for_agent_id: item.recorded_for_agent_id ?? o.declaration_owner_agent_id} : {}),
        basis_current: (item.basis_digest ?? o.review!.basis_digest) === basis}))}} : {}),
      review_basis_current: !!o.review && o.review.basis_digest === basis,
      // The source checkpoint includes current declared work and its completed
      // execution identity. Display/source bookkeeping does not create work.
      basis_digest: canonicalAuthoritySha256({goal_id: goalId, goal_ref: state.goal_ref,
        outcome_id: o.id, owner_agent_id: o.owner_agent_id, work_basis: basis,
        completions: o.todo_ids.map(key => ({todo_id: key, ...Object.fromEntries(
          ["completion_turn_key", "completion_receipt_id", "completion_validation_sha256", "completion_result"]
            .filter(field => work.get(key)?.[field] !== undefined).map(field => [field, work.get(key)![field]]))}))}),
      work: o.todo_ids.map(key => {
        const todo = work.get(key);
        const awaiting = todo && waitingWithoutSuccessor(todo, work, waiting);
        // Keep the ordinary work shape and its revision-bound acknowledgement stable.
        return {todo_id: key, status: todo?.status ?? "missing",
          ...(todo && !isAdvancementClass(todo.task_class) ? {task_class: todo.task_class} : {}),
          ...(awaiting ? {waiting_without_successor: true} : {}),
          ...(todo && isAdvancementClass(todo.task_class) && (awaiting || todo.status === "blocked" || todo.status === "deferred")
            ? waitEvidence(todo) : {})};
      })}; }),
    execution_authority_granted: false, goal_completion_assessed: false}, acceptance);
}

/** Structural first-plan readback, not evidence of comprehension or acceptance.
 * This projection shares the exact canonical declaration/lifetime observation.
 * Hosts check returned Todo ids against it without inventing semantic criteria. */
export function outcomePlanningReadback(acceptance: JsonObject, agentId: string): JsonObject {
  const declaration = acceptance.outcome_requirements as JsonObject | undefined;
  const current = declaration?.current_lifetime === true;
  const outcomes = current ? (declaration!.outcomes as JsonObject[])
    .filter(outcome => outcome.owner_agent_id === agentId) : [];
  return {agent_id: agentId, declaration_current: current && outcomes.length > 0,
    outcome_ids: outcomes.map(outcome => outcome.id),
    linked_todo_ids: [...new Set(outcomes.flatMap(outcome => outcome.todo_ids as string[]))]};
}

/** Suggest reading order from registered relationships, never reading obligations.
 * Use the complete canonical work snapshot and the existing relation owner;
 * the bounded planning horizon cannot establish this registered-relation closure.
 * Unknown relationships widen suggestions, never force a full-file model read.
 * Ownership alone neither establishes relevance nor proves independence.
 */
export function outcomeContextNavigation(head: JsonObject, goalId: string, agentId: string,
  todoId: string | null, acceptance: JsonObject): JsonObject | null {
  const declaration = acceptance.outcome_requirements as JsonObject | undefined;
  if (!declaration || !Array.isArray(declaration.outcomes)) return null;
  const outcomes = declaration.outcomes as JsonObject[];
  const work = indexCoordinationProjectionTodos(head, goalId).todos;
  const suggested = new Set<string>();
  const related = new Set<string>();
  const reasons = new Set<string>();
  if (declaration.current_lifetime !== true) reasons.add("outcome_lifetime_unavailable");
  if (todoId !== null) {
    related.add(todoId);
    if (!work.has(todoId) || !outcomes.some(o => (o.todo_ids as string[]).includes(todoId)))
      reasons.add("selected_work_unbound");
  } else {
    const owned = outcomes.filter(outcome => outcome.owner_agent_id === agentId);
    if (!owned.length) return null;
    for (const [id, item] of work) {
      if (item.role === "agent" && item.claimed_by === agentId && item.status !== "done" &&
          item.archive_state !== "archived") related.add(id);
    }
    for (const outcome of owned) suggested.add(String(outcome.id));
  }
  if (Array.isArray(acceptance.criteria) && acceptance.criteria.length &&
      (acceptance.scope as JsonObject | undefined)?.kind !== "selected_work")
    reasons.add("goal_wide_acceptance");
  const adjacency = new Map<string, Set<string>>();
  const connect = (left: string, right: string) => {
    for (const [from, to] of [[left, right], [right, left]]) {
      const neighbors = adjacency.get(from) ?? new Set<string>();
      neighbors.add(to); adjacency.set(from, neighbors);
    }
  };
  const rows = [...work.values()].map(todo => ({todo_id: String(todo.todo_id),
    successor_todo_ids: (todo.successor_todo_ids ?? []) as string[],
    ...Object.fromEntries(["unblocks_todo_id", "superseded_by", "resume_when"]
      .filter(key => typeof todo[key] === "string" && todo[key] !== "")
      .map(key => [key, todo[key]]))}));
  const sharedRefs = new Map<string, string>();
  for (const relation of projectRelations(rows)) {
    const target = todoRef(relation.to_ref);
    if (target !== null) {
      if (!work.has(target)) reasons.add("work_relation_unavailable");
      else connect(relation.from_todo_id, target);
    } else if (relation.relation === "resumes_when") {
      // Exact external conditions may be shared without naming a Todo.
      // No substring/prose matching or invented cross-Agent dependency.
      const normalized = normalizeTodoResumeWhen({
        schema_version: TODO_RESUME_NORMALIZE_REQUEST_SCHEMA_VERSION, resume_when: relation.to_ref,
      });
      if (normalized === null) { reasons.add("work_relation_unavailable"); continue; }
      const key = `${relation.relation}:${normalized}`;
      const previous = sharedRefs.get(key);
      if (previous) connect(previous, relation.from_todo_id);
      else sharedRefs.set(key, relation.from_todo_id);
    } else reasons.add("work_relation_unavailable");
  }
  const checkScope = acceptance.scope as JsonObject | undefined;
  if (checkScope?.kind === "selected_work" && Array.isArray(checkScope.todo_ids)) {
    const ids = checkScope.todo_ids as string[];
    for (const key of ids) {
      if (!work.has(key)) reasons.add("acceptance_work_unavailable");
      else if (ids[0]) connect(ids[0], key);
    }
  }
  const materialWork = new Map<string, string>();
  for (const outcome of outcomes) {
    const ids = outcome.todo_ids as string[];
    if (!Array.isArray(ids) || !ids.length || ids.some(key => !work.has(key))) {
      reasons.add("outcome_work_unavailable"); continue;
    }
    // One outcome may legitimately span several Agents' work. Ownership is
    // not a substitute for its actual linked tasks or their shared acceptance.
    for (const key of ids) connect(ids[0], key);
    // A common declared request or evidence item may carry shared obligations
    // or opposing interpretations. Expand its actual work without deciding
    // relevance from descriptions or promoting either review to acceptance.
    const refs = [...(outcome.sources as JsonObject[]).map(source => String(source.ref)),
      ...(outcome.requirements as JsonObject[]).flatMap(r =>
        ((r.agent_review as JsonObject | undefined)?.evidence_refs ?? []) as string[])];
    for (const ref of refs) {
      const previous = materialWork.get(ref);
      if (previous) connect(previous, ids[0]);
      else materialWork.set(ref, ids[0]);
    }
    // A failed/stale current observation cannot be hidden solely by ownership;
    // its related work and complete evidence also need assessment.
    if ((outcome.requirements as JsonObject[]).some(r => r.status === "failed" || r.status === "stale"))
      suggested.add(String(outcome.id));
    if (suggested.has(String(outcome.id))) for (const key of ids) related.add(key);
  }
  const queue = [...related];
  for (let cursor = 0; cursor < queue.length; cursor++) for (const next of adjacency.get(queue[cursor]) ?? []) {
    if (!related.has(next)) { related.add(next); queue.push(next); }
  }
  for (const outcome of outcomes) {
    if ((outcome.todo_ids as string[]).some(key => related.has(key))) suggested.add(String(outcome.id));
  }
  if (reasons.size) for (const outcome of outcomes) suggested.add(String(outcome.id));
  return {schema_version: OUTCOME_CONTEXT_NAVIGATION_SCHEMA, goal_id: goalId, agent_id: agentId, todo_id: todoId,
    outcome_revision: declaration.revision,
    acceptance_digest: canonicalAuthoritySha256(acceptance),
    coverage_complete: reasons.size === 0, limitations: [...reasons].sort(),
    suggested_outcome_ids: outcomes.filter(o => suggested.has(String(o.id))).map(o => o.id),
    instruction: "Navigation from registered work relationships, not a reading gate or a proof of independence. " +
      "Start with the suggested outcomes; inspect other criteria, shared constraints and contrary evidence when the decision needs them. " +
      "All outcomes remain in goal_acceptance_contract. Use the same capture's generic field index and selectors for detail. " +
      "Incomplete coverage calls for judgment and relevant expansion, not an automatic full-file read. " +
      "Goal intent, required criteria, permissions, stops and verification obligations still apply."};
}

/** Public full readback only. An accepted requirement here came from a
 * configured check. It cannot attest real usage or a user's decision.
 * Never join on criterion id again: outcome scope and coverage are already
 * resolved in observeOutcomeRequirements, including partially failed runs. */
export function withOutcomeCheckEvidence(contract: JsonObject): JsonObject {
  const declaration = contract.outcome_requirements as JsonObject | undefined;
  if (declaration?.current_lifetime !== true || !contract.verification) return contract;
  const outcomes = (declaration.outcomes as Outcome[]).map(outcome => ({...outcome,
    requirements: outcome.requirements.map(row => row.status === "accepted"
      ? {...row, verification_layer: "formal_verified"} : row)}));
  return {...contract, outcome_requirements: {...declaration, outcomes}};
}

/** Re-use after the host observes oracle freshness; raw stored evidence cannot
 * become a current passing result without those observations. No state writes. */
export function observeOutcomeRequirements(declaration: JsonObject, acceptance: JsonObject,
  oracleObservations: JsonObject[] = []): JsonObject {
  const current = declaration.current_lifetime === true;
  const allCriteria = (acceptance.criteria ?? []) as JsonObject[], tasks = (acceptance.tasks ?? []) as JsonObject[];
  const goalScope = (acceptance.scope as JsonObject | undefined)?.kind === "goal";
  const criteriaForOutcome = (outcomeId: string): JsonObject[] =>
    acceptance.outcome_id === outcomeId || (acceptance.outcome_id === undefined && !goalScope)
      ? allCriteria : [];
  const outcomes = (declaration.outcomes as (Outcome & {basis_digest?: string; review_basis_current: boolean; work: {todo_id: string; status: string; task_class?: string; waiting_without_successor?: boolean}[]})[]).map(o => ({...o,
    requirements: o.requirements.map(({verification_layer: _previousLayer, ...r}) => {
      const criteria = criteriaForOutcome(o.id);
      const criterion = criteria.find(c => c.id === r.id && c.description === r.description);
      const covered = goalScope || o.todo_ids.length > 0 && o.todo_ids.every(key => tasks.some(t => t.todo_id === key && t.state === "ready" && (t.criterion_ids as string[]).includes(r.id)));
      const oracle = criterion?.oracle as JsonObject | undefined;
      const receipt = acceptance.verification as JsonObject | null | undefined;
      const ownResult = (receipt?.results as JsonObject[] | undefined)?.find(result => result.criterion_id === r.id);
      const passed = acceptance.status === "accepted" || acceptance.status === "failed" && receipt?.todo_id === null
        && receipt.contract_revision === acceptance.revision && receipt.contract_digest === acceptance.digest && ownResult?.passed === true;
      // A passing result still needs fresh evidence. Its sibling's failure
      // cannot turn a missing or stale observation into a failed check.
      const checked = current && criterion && covered && passed && (!oracle || oracle.state === "current");
      const review = o.review?.items.find(item => item.id === r.id) ?? r.agent_review as (ReviewItem & {basis_current?: boolean}) | undefined;
      const reviewCurrent = current && ((review as (ReviewItem & {basis_current?: boolean}) | undefined)?.basis_current ?? o.review_basis_current ?? false);
      const configured = criteria.some(c => c.id === r.id);
      return {...r, ...(review ? {agent_review: {...review, basis_current: reviewCurrent, independently_verified: false}} : {}),
        planning_satisfied: !!checked || (!configured && reviewCurrent && review?.conclusion === "met"),
        status: checked ? "accepted" : current && criterion && covered && !passed ? acceptance.status : "unverified"};
    }),
  }));
  const uncovered = current ? outcomes.flatMap(outcome => {
    const unmet = outcome.requirements.filter(r => !r.planning_satisfied).map(r => r.id);
    const remaining = outcome.work.filter(w => isAdvancementClass(w.task_class) && w.status !== "done" && w.status !== "missing");
    if (!unmet.length || remaining.some(w => w.status !== "blocked" && w.status !== "deferred" && !w.waiting_without_successor)) return [];
    // A whole-outcome link does not establish that every unmet requirement
    // shares a Todo's wait. The existing revision-bound ACK records that review.
    const waitingOnLinkedWork = remaining.length > 0;
    const criteria = criteriaForOutcome(outcome.id)
      .filter(criterion => outcome.requirements.some(requirement => requirement.id === criterion.id));
    const receipt = acceptance.verification as JsonObject | null | undefined;
    const regressions = receipt?.regression_refs as JsonObject | undefined;
    const basis = {outcome_id: outcome.id, basis_digest: outcome.basis_digest ?? null, work: outcome.work,
      requirements: outcome.requirements.map(({id, status, planning_satisfied, agent_review}) => ({id, status, planning_satisfied,
        ...(agent_review ? {agent_review: {conclusion: agent_review.conclusion,
          evidence_refs: [...new Set(agent_review.evidence_refs)].sort(), basis_current: agent_review.basis_current}} : {})})),
      checks: criteria.length ? {revision: acceptance.revision ?? null, digest: acceptance.digest ?? null, status: acceptance.status ?? null,
        criteria, verification: receipt ? {contract_revision: receipt.contract_revision ?? null, contract_digest: receipt.contract_digest ?? null,
          todo_id: receipt.todo_id ?? null, results: (receipt.results as JsonObject[] ?? []).filter(result => criteria.some(c => c.id === result.criterion_id))
            .map(result => checkpointResult(result, regressions))} : null,
        observations: oracleObservations.filter(row => criteria.some(c => c.id === row.criterion_id))} : null};
    return [{outcome, unmet, basis, waitingOnLinkedWork}];
  }) : [];
  // One scoped source checkpoint covers the complete uncovered set, including
  // outcomes beyond the three detailed replan triggers. This remains an ACK
  // over canonical evidence, not another ledger or an acceptance verdict.
  const revisions = new Map([...new Set(uncovered.map(row => row.outcome.owner_agent_id))].map(agent => [agent,
    canonicalAuthoritySha256(uncovered.filter(row => row.outcome.owner_agent_id === agent)
      .sort((left, right) => left.outcome.id < right.outcome.id ? -1 : left.outcome.id > right.outcome.id ? 1 : 0)
      .map(row => row.basis))]));
  const gaps = uncovered.map(({outcome, unmet, waitingOnLinkedWork}) => ({kind: "goal_outcome_uncovered", source: "goal_acceptance_contract", agent_id: outcome.owner_agent_id,
      outcome_id: outcome.id, requirement_ids: unmet, frontier_revision: revisions.get(outcome.owner_agent_id)!,
      replan_trigger_summary: waitingOnLinkedWork
        ? `All remaining advancement work linked to outcome ${outcome.id} is waiting. Check which unmet requirements can proceed independently and record the scope of any necessary wait.`
        : `Outcome ${outcome.id} still has unmet requirements without active linked work.`,
      acceptance_summary: outcome.objective, vision_todo_ids: [],
      resolution_hint: "Read goal-acceptance inspect; preserve its original objective and cumulative requirements. " +
        "Link concrete existing or successor work with goal-acceptance refine, or record the actual acceptance/owner blocker. " +
        "Default review records evidence and unmet requirements; configured checks remain authoritative. Todo completion alone cannot settle requirements."}));
  return {...declaration, outcomes: outcomes.map(({review: _review, review_basis_current: _basis, ...outcome}) => outcome), acceptance_gaps: gaps};
}
