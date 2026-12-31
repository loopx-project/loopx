import {withOutcomeCheckEvidence} from "./outcome_requirements.ts";
import {bindGoalOutcomesStateOwner, GoalOutcomeValidationError, goalOutcomeCheckBasis, refineGoalOutcome, handoffGoalOutcomes,
  outcomeContextNavigation, outcomePlanningReadback, serializeGoalOutcomes} from "./outcome_requirements.ts";
/** Acceptance effects use the existing canonical head, CAS and operation journal.
 * Only trusted local owner/host adapters may invoke these mutation exports. */
import {isAbsolute} from "node:path";
import type {JsonObject} from "../effect_program.ts";
import type {AuthorityStore, AuthorityStoreHead, AuthorityStoreLoadResult} from "../coordination/authority_store.ts";
import {authorityStoreSourceAuthority} from "../coordination/authority_store.ts";
import {AuthorityStoreProtocolError, canonicalAuthorityObject, canonicalAuthoritySha256,
  requireAuthorityStoreId} from "../coordination/authority_store_codec.ts";
import {CoordinationCommandReceipt} from "../coordination/command_receipt.ts";
import {withCanonicalWriter} from "../coordination/local_authority_write.ts";
import {openLocalAuthorityStore, localAuthorityOpenFailure} from "../coordination/local_authority_provider.ts";
import {GoalAcceptanceRead, GOAL_ACCEPTANCE_SCHEMA, clearedGoalAcceptance, acceptanceKeys, acceptanceRequire, acceptanceTask,
  acceptanceText, acceptanceTodos, acceptanceCompletionRequirements, bindGoalAcceptanceStateOwner,
  goalAcceptanceTodoDigest, goalAcceptanceWorkDigest, normalizeAcceptanceResults,
  resolveGoalAcceptanceDocument, projectGoalAcceptance, readGoalAcceptance, readGoalAcceptanceAuthority,
  type AcceptanceDocument, type AcceptanceState, type AcceptanceVerification} from "./acceptance_contract.ts";
import { BARE_SHA256_PATTERN } from "../content_digest.ts";
import {GOAL_ACCEPTANCE_LIFECYCLE_SCHEMA, GOAL_ACCEPTANCE_LIFECYCLE_OPERATION_SCHEMA, parseGoalAcceptanceLifecycleTransition, parseWireExactGoalRef,
  readGoalAcceptanceLifecycle, sameExactGoalRef, type GoalAcceptanceLifecycle,
  type GoalAcceptanceLifecycleTransition, type WireExactGoalRef} from "./acceptance_lifecycle.ts";

import {validateOracleResults} from "./acceptance_oracle.ts";
import {reviseGoalObjective, adoptGoalObjective, goalObjectiveWorkDigest, goalObjectiveWorkGuard, readGoalObjective, currentGoalObjective} from "./goal_objective.ts";
import {
  AcceptanceTreeValidationError,
  bindGoalAcceptanceTreeOwner,
  bootstrapAcceptanceTree,
  evaluateAcceptanceTree,
  evolveAcceptanceTree,
  readGoalAcceptanceTree,
  resolveAcceptanceTreeOwnerGate,
  type AcceptanceTreeEvaluationInput,
  type AcceptanceTreeEvolutionPatch,
  type AcceptanceTreeState,
} from "./acceptance_tree.ts";
import {projectCoreGoal} from "../work_items/replan_context.ts";

const RESULT_SCHEMA = "loopx_goal_acceptance_result_v0";
const RECEIPT_SCHEMA = "loopx_goal_acceptance_operation_v0";
const LIFECYCLE_RECEIPT_SCHEMA = GOAL_ACCEPTANCE_LIFECYCLE_OPERATION_SCHEMA;
const REQUEST_FIELDS = ["goal_id", "operation_id", "actor_agent_id", "expected_provider_revision"];
const LOCAL_FIELDS = ["runtime_root", "dry_run"];

function mutationRequest(value: unknown, verification: boolean): JsonObject {
  const request = canonicalAuthorityObject(value, "acceptance request");
  // The verify operation is registered only for the trusted execution adapter;
  // its wire call need not impersonate an owner. Explicit Agent actors fail.
  if (verification && !Object.hasOwn(request, "actor_agent_id")) request.actor_agent_id = null;
  acceptanceKeys(request, [...REQUEST_FIELDS, ...(verification ? ["contract_digest", "revision", "results"] : ["document"])],
    [...LOCAL_FIELDS, "goal_ref", ...(verification ? ["todo_id"] : ["disable", "review_context_digest"])]);
  acceptanceRequire(request.actor_agent_id === null, "goal acceptance mutation requires the trusted owner/host; agent actors cannot configure or attest acceptance");
  for (const field of ["goal_id", "operation_id", "expected_provider_revision"]) {
    requireAuthorityStoreId(request[field], field);
  }
  acceptanceText(request.operation_id, "acceptance operation id", 256);
  acceptanceRequire(request.dry_run === undefined || typeof request.dry_run === "boolean", "dry_run must be boolean");
  if (!verification) acceptanceRequire(request.disable === undefined || typeof request.disable === "boolean", "disable must be boolean");
  if (request.review_context_digest !== undefined) acceptanceRequire(
    typeof request.review_context_digest === "string" && BARE_SHA256_PATTERN.test(request.review_context_digest)
      && request.document !== null && request.disable !== true,
    "review context requires a document and its typed acceptance digest");
  if (request.goal_ref !== undefined) parseWireExactGoalRef(request.goal_ref, "acceptance request goal_ref");
  return request;
}
function source(store: AuthorityStore, result: JsonObject): JsonObject {
  return {...result, source_authority: authorityStoreSourceAuthority(store),
    decision_read_from_provider: true, legacy_fallback_used: false};
}
function failure(reason_code: string, reason: string): JsonObject & {schema_version: typeof RESULT_SCHEMA} {
  return {schema_version: RESULT_SCHEMA, status: "failed", changed: false, reason_code, reason};
}
function receiptFor(
  request: JsonObject,
  kind:
    | "configure"
    | "verify"
    | "refine"
    | "handoff"
    | "revise-objective"
    | "adopt-objective"
    | "tree",
) {
  // Transport location and dry-run are not operation content. Everything else,
  // including the exact supplied document/results and expected CAS, is bound.
  const content = Object.fromEntries(Object.entries(request).filter(([key]) => !LOCAL_FIELDS.includes(key)));
  const identity = {schema_version: RECEIPT_SCHEMA, operation_id: String(request.operation_id),
    goal_id: String(request.goal_id), request_sha256: canonicalAuthoritySha256({kind, ...content})};
  const receipt = new CoordinationCommandReceipt({result_schema: RESULT_SCHEMA, identity, failure,
    decode: original => ({fields: canonicalAuthorityObject(original.result, "acceptance operation result"), changed: true})});
  return {identity, receipt};
}
/** The pre-v2 public adapter always included disable, even when false.
 * Recover only that exact retained wire identity; never retry a mutation or
 * rewrite a receipt. Current requests keep their original hash for new writes. */
async function configureReceiptReadback(store: AuthorityStore, request: JsonObject, result: JsonObject): Promise<JsonObject> {
  if (result.reason_code !== "coordination_operation_identity_mismatch" || Object.hasOwn(request, "disable")) return result;
  // The old adapter also allowed document:null with its default disable:false.
  for (const disable of request.document === null ? [true, false] : [false]) {
    const legacy = receiptFor({...request, disable}, "configure");
    const replay = await legacy.receipt.read(store);
    if (replay?.status === "replayed") return replay;
  }
  return result;
}
function requestGoalRef(request: JsonObject): WireExactGoalRef | null {
  return request.goal_ref === undefined
    ? null
    : parseWireExactGoalRef(request.goal_ref, "acceptance request goal_ref");
}
function lifecycleFailure(reason_code: string, reason: string): JsonObject {
  return {status: "failed", changed: false, reason_code, reason};
}
function validateCurrentLifecycle(head: JsonObject, request: JsonObject): JsonObject | null {
  const lifecycle = readGoalAcceptanceLifecycle(head, String(request.goal_id));
  const goalRef = requestGoalRef(request);
  if (lifecycle === null) {
    return null;
  }
  if (goalRef === null) return lifecycleFailure("goal_acceptance_goal_instance_missing",
    "Exact Goal acceptance authority requires goal_ref.");
  if (!sameExactGoalRef(lifecycle.goal_ref, goalRef)) return lifecycleFailure(
    "goal_acceptance_goal_instance_mismatch",
    "Goal acceptance authority belongs to another Goal instance.",
  );
  if (lifecycle.state === "retiring") return lifecycleFailure("goal_acceptance_goal_retiring",
    "The Goal instance is retiring; acceptance mutation is closed.");
  return null;
}
function current(loaded: AuthorityStoreLoadResult, request: JsonObject): AuthorityStoreHead | JsonObject {
  if (loaded.status !== "loaded") return {...loaded};
  if (loaded.provider_revision !== request.expected_provider_revision) return {
    status: "conflict", changed: false, reason_code: "goal_acceptance_provider_revision_mismatch",
    conflict_kind: "provider_revision_mismatch", current_provider_revision: loaded.provider_revision};
  acceptanceTodos(loaded.head, String(request.goal_id));
  const lifecycleFailure = validateCurrentLifecycle(loaded.head, request);
  if (lifecycleFailure) return lifecycleFailure;
  return loaded;
}
function loaded(value: AuthorityStoreHead | JsonObject): value is AuthorityStoreHead {
  return "status" in value && value.status === "loaded";
}
/** Only this owner classifies the work and governance an owner reviewed.
 * Verification observations and unrelated provider writes cannot change it. */
function reviewContext(head: JsonObject, goalId: string, document: AcceptanceDocument): string {
  const state = readGoalAcceptance(head, goalId);
  return canonicalAuthoritySha256({goal_id: goalId, document,
    ...(document.outcome_id === undefined ? {} : {outcome: goalOutcomeCheckBasis(head, goalId, document.outcome_id)}),
    lifecycle: readGoalAcceptanceLifecycle(head, goalId),
    configuration_revision: readGoalAcceptanceAuthority(head, goalId).configuration_revision,
    contract: state === null ? null : {...state, verification: null},
    work_digest: goalAcceptanceWorkDigest(head, goalId, document.scope)});
}
async function replayWithCurrentProjection(
  store: AuthorityStore,
  result: JsonObject,
  goalId: string,
): Promise<JsonObject> {
  const projectsContract = Object.hasOwn(result, "goal_acceptance_contract");
  const projectsLifecycle = Object.hasOwn(result, "goal_acceptance_lifecycle");
  if (!projectsContract && !projectsLifecycle) {
    return source(store, {...result, projection_delivery: "not_required"});
  }
  const current = await store.loadAuthority();
  const contract = current.status === "loaded"
    ? projectGoalAcceptance(current.head, goalId) : {authority_status: current.status};
  const lifecycle = current.status === "loaded"
    ? readGoalAcceptanceLifecycle(current.head, goalId) : null;
  return source(store, {...result,
    ...(projectsContract ? {goal_acceptance_contract: contract} : {}),
    ...(projectsLifecycle ? {goal_acceptance_lifecycle: lifecycle} : {}),
    projection_delivery: "not_required"});
}
async function commit(store: AuthorityStore, request: JsonObject, head: AuthorityStoreHead,
  state: AcceptanceState | null, command: ReturnType<typeof receiptFor>, kind: "configure" | "verify"): Promise<JsonObject> {
  const next: JsonObject = {...head.head};
  const goalRef = requestGoalRef(request);
  const lifecycle = readGoalAcceptanceLifecycle(head.head, String(request.goal_id));
  const committedState = goalRef !== null && lifecycle === null && state !== null
    ? bindGoalAcceptanceStateOwner(state, goalRef) : state;
  if (goalRef !== null && lifecycle === null) {
    next.goal_acceptance_lifecycle = {
      schema_version: GOAL_ACCEPTANCE_LIFECYCLE_SCHEMA,
      state: "active",
      goal_ref: goalRef,
    };
    const outcomes = bindGoalOutcomesStateOwner(head.head, String(request.goal_id), goalRef);
    if (outcomes !== null) next.goal_outcomes = serializeGoalOutcomes(outcomes);
  }
  next.goal_acceptance = committedState ?? clearedGoalAcceptance(
    readGoalAcceptanceAuthority(head.head, String(request.goal_id)).configuration_revision + 1, goalRef);
  const reviewed = kind === "configure" && request.document !== null && committedState !== null;
  const result = {goal_id: request.goal_id, operation_id: request.operation_id,
    goal_acceptance_contract: projectGoalAcceptance(next, String(request.goal_id)),
    ...(reviewed && request.review_context_digest !== undefined ? {
      review_context_digest: reviewContext(next, String(request.goal_id), committedState.document),
    } : {})};
  if (request.dry_run === true) return source(store, {status: "planned", dry_run: true, changed: false,
    provider_revision: head.provider_revision, ...result,
    ...(reviewed && committedState.document.outcome_id !== undefined ? {resolved_document: committedState.document} : {}),
    ...(reviewed ? {review_context_digest: reviewContext(head.head, String(request.goal_id), committedState.document)} : {})});
  const committed = await command.receipt.commit(store, {
    // Reviewed-context admission may accept an unrelated intervening write.
    // CAS still compares the exact head just observed; receipt identity retains
    // the original request, including its original revision and review digest.
    operation_id: String(request.operation_id), expected_provider_revision: head.provider_revision,
    next_projection: next,
    events: [{schema_version: RECEIPT_SCHEMA, kind: `goal_acceptance_${kind}`, goal_id: request.goal_id,
      operation_id: request.operation_id, revision: committedState?.revision ?? null,
      digest: committedState?.digest ?? null}],
    receipts: [{...command.identity, result}],
  });
  // No Todo/Markdown display document changes in this transaction.
  const recovered = kind === "configure" ? await configureReceiptReadback(store, request, committed) : committed;
  return replayWithCurrentProjection(store, recovered, String(request.goal_id));
}

/** Append planning requirements without configuring checks or changing Goal/Todo intent. */
export async function refineGoalAcceptanceOutcome(store: AuthorityStore, value: JsonObject): Promise<JsonObject> {
  const request = canonicalAuthorityObject(value, "outcome refinement request");
  acceptanceKeys(request, [...REQUEST_FIELDS, "refinement"], [...LOCAL_FIELDS, "goal_ref", "reviewed_work_update"]);
  for (const key of ["goal_id", "operation_id", "expected_provider_revision"]) requireAuthorityStoreId(request[key], key);
  acceptanceRequire(request.actor_agent_id === null || typeof request.actor_agent_id === "string" && !!request.actor_agent_id, "outcome actor is required");
  acceptanceRequire(request.dry_run === undefined || typeof request.dry_run === "boolean", "dry_run must be boolean");
  const command = receiptFor(request, "refine");
  const readback = async (result: JsonObject): Promise<JsonObject> => {
    // Older refreshes stored the same review before considering their later
    // attachment. Exact legacy recovery is read-only; never upgrade its basis.
    if (result.reason_code !== "coordination_operation_identity_mismatch" || request.reviewed_work_update === undefined) return result;
    const {reviewed_work_update: _update, ...legacyRequest} = request;
    const legacy = await receiptFor(legacyRequest, "refine").receipt.read(store);
    return legacy?.status === "replayed" ? legacy : result;
  };
  const replay = await command.receipt.read(store);
  if (replay) return replayWithCurrentProjection(store, await readback(replay), String(request.goal_id));
  const observation = await command.receipt.observe(store);
  if (observation.kind === "receipt") return replayWithCurrentProjection(store, await readback(observation.result), String(request.goal_id));
  const head = current(observation.authority, request);
  if (!loaded(head)) return source(store, head);
  const goalId = String(request.goal_id), goalRef = requestGoalRef(request);
  const state = refineGoalOutcome(head.head, goalId, goalRef, request.actor_agent_id as string | null, request.refinement,
    request.reviewed_work_update);
  const next: JsonObject = {...head.head, goal_outcomes: serializeGoalOutcomes(state)};
  // Bind a first exact-lifetime declaration to the same lifecycle owner as checks.
  if (goalRef !== null && readGoalAcceptanceLifecycle(head.head, goalId) === null) {
    const plan = planLifecycleTransition(head.head, goalId, {kind: "bind_existing", goal_ref: goalRef});
    if (plan.kind === "failure") return source(store, failure(plan.reason_code, plan.reason));
    next.goal_acceptance_lifecycle = plan.lifecycle;
    if (plan.kind === "commit" && plan.acceptance !== null) next.goal_acceptance = plan.acceptance;
  }
  const result = {goal_id: goalId, operation_id: request.operation_id, goal_acceptance_contract: projectGoalAcceptance(next, goalId)};
  if (request.dry_run === true) return source(store, {status: "planned", changed: false, dry_run: true, provider_revision: head.provider_revision, ...result});
  // Keep first lifetime binding and successor declarations even if their
  // numeric revisions coincide with those of the previous lifetime.
  const prior = head.head.goal_outcomes as JsonObject | undefined;
  if (prior?.revision === state.revision && next.goal_acceptance_lifecycle === head.head.goal_acceptance_lifecycle &&
      canonicalAuthoritySha256(prior) === canonicalAuthoritySha256(next.goal_outcomes))
    return source(store, {status: "no_change", changed: false, provider_revision: head.provider_revision, ...result});
  const committed = await command.receipt.commit(store, {operation_id: String(request.operation_id), expected_provider_revision: head.provider_revision,
    // Replay already reconstructs the current projection. Record-format receipts
    // retain operation identity without copying the growing contract per edit.
    next_projection: next, events: [{schema_version: RECEIPT_SCHEMA, kind: "goal_outcome_refined", goal_id: goalId,
      operation_id: request.operation_id, revision: state.revision}], receipts: [{...command.identity,
        result: state.schema_version === "loopx_goal_outcomes_v0" ? result : {...result, goal_acceptance_contract: {}}}]});
  return replayWithCurrentProjection(store, committed, goalId);
}

/** Owner-only transfer. Replay the original atomic selection even after a later
 * registration or outcome changes. The roster is observed anew for a fresh write. */
async function handoffGoalAcceptanceOutcomes(store: AuthorityStore, request: JsonObject): Promise<JsonObject> {
  acceptanceKeys(request, [...REQUEST_FIELDS, "document", "registered_agents"], [...LOCAL_FIELDS, "goal_ref"]);
  acceptanceRequire(request.actor_agent_id === null, "outcome handoff requires the local owner");
  acceptanceRequire(request.dry_run === undefined || typeof request.dry_run === "boolean", "dry_run must be boolean");
  for (const key of ["goal_id", "operation_id", "expected_provider_revision"]) requireAuthorityStoreId(request[key], key);
  const {registered_agents, ...intent} = request;
  const command = receiptFor(intent, "handoff");
  const observed = await command.receipt.observe(store);
  const goalId = String(request.goal_id);
  if (observed.kind === "receipt") return replayWithCurrentProjection(store, observed.result, goalId);
  const head = current(observed.authority, request);
  if (!loaded(head)) return source(store, head);
  const state = handoffGoalOutcomes(head.head, goalId, requestGoalRef(request), request.document, registered_agents);
  const next = {...head.head, goal_outcomes: serializeGoalOutcomes(state)};
  const result = {goal_id: goalId, operation_id: request.operation_id, handoff: request.document};
  if (request.dry_run === true) return source(store, {...result, status: "planned", dry_run: true, changed: false,
    provider_revision: head.provider_revision, goal_acceptance_contract: projectGoalAcceptance(next, goalId)});
  const committed = await command.receipt.commit(store, {operation_id: String(request.operation_id),
    expected_provider_revision: head.provider_revision, next_projection: next,
    events: [{schema_version: RECEIPT_SCHEMA, kind: "goal_outcomes_handed_off", ...result, revision: state.revision}],
    receipts: [{...command.identity, result: {...result, goal_acceptance_contract: {}}}]});
  return replayWithCurrentProjection(store, committed, goalId);
}

/** Shared objective revisions retain root commitments, checks, Todos and leases.
 * Only the owner applies a revision; an Agent may acknowledge only its own work. */
export async function updateGoalObjective(store: AuthorityStore, request: JsonObject): Promise<JsonObject> {
  acceptanceKeys(request, [...REQUEST_FIELDS, "operation", "document", "source_objective", "registered_agents"], [...LOCAL_FIELDS, "goal_ref", "review_objective_digest"]);
  acceptanceRequire(request.operation === "revise-objective" || request.operation === "adopt-objective", "unsupported objective operation");
  for (const field of ["goal_id", "operation_id", "expected_provider_revision"]) requireAuthorityStoreId(request[field], field);
  acceptanceRequire(Array.isArray(request.registered_agents), "registered Agents are required");
  const actor = request.actor_agent_id;
  acceptanceRequire(request.operation === "revise-objective" ? actor === null : typeof actor === "string" && request.registered_agents.includes(actor),
    "only the trusted owner may revise the shared objective; adoption requires the registered Agent itself");
  acceptanceRequire(request.dry_run === undefined || typeof request.dry_run === "boolean", "dry_run must be boolean");
  // Source observations are current admission facts, not caller retry content.
  const {source_objective: _source, registered_agents: _agents, ...content} = request;
  acceptanceRequire(request.review_objective_digest === undefined || request.operation === "revise-objective"
    && typeof request.review_objective_digest === "string" && BARE_SHA256_PATTERN.test(request.review_objective_digest), "invalid reviewed objective digest");
  const command = receiptFor(content, request.operation);
  const observation = await command.receipt.observe(store);
  if (observation.kind === "receipt") return replayWithCurrentProjection(store, observation.result, String(request.goal_id));
  // Recheck the exact reviewed objective below; unrelated work/peer writes
  // need no new owner review. Commit still compares the observed provider head.
  const head = current(observation.authority, request.review_objective_digest !== undefined && observation.authority.status === "loaded"
    ? {...request, expected_provider_revision: observation.authority.provider_revision} : request);
  if (!loaded(head)) return source(store, head);
  const goalId = String(request.goal_id), goalRef = requestGoalRef(request);
  const next: JsonObject = {...head.head};
  if (goalRef !== null && readGoalAcceptanceLifecycle(next, goalId) === null) {
    const plan = planLifecycleTransition(next, goalId, {kind: "bind_existing", goal_ref: goalRef});
    if (plan.kind === "failure") return source(store, failure(plan.reason_code, plan.reason));
    next.goal_acceptance_lifecycle = plan.lifecycle;
    if (plan.kind === "commit" && plan.acceptance !== null) next.goal_acceptance = plan.acceptance;
    acceptanceRequire(readGoalObjective(head.head) === null, "bind existing objective history through the source lifecycle owner before changing its lifetime");
  }
  const root = head.head.shared_goal_intent as JsonObject | undefined;
  next.goal_objective = request.operation === "revise-objective"
    ? reviseGoalObjective(next, goalRef, (root?.root_intent as JsonObject | undefined)?.objective ?? projectCoreGoal(request.source_objective).objective, request.registered_agents, request.document)
    : adoptGoalObjective(next, String(actor), request.document);
  const objective = readGoalObjective(next)!;
  if (request.review_objective_digest !== undefined && objective.revisions.at(-1)!.digest !== request.review_objective_digest)
    return source(store, failure("goal_acceptance_contract_stale", "The reviewed objective basis changed; review a fresh proposal."));
  const result = {goal_id: goalId, operation_id: request.operation_id, goal_acceptance_contract: projectGoalAcceptance(next, goalId)};
  if (request.dry_run === true) return source(store, {status: "planned", changed: false, dry_run: true, provider_revision: head.provider_revision, ...result});
  if (request.operation === "adopt-objective" && canonicalAuthoritySha256(next) === canonicalAuthoritySha256(head.head))
    return source(store, {status: "no_change", changed: false, provider_revision: head.provider_revision, ...result});
  const committed = await command.receipt.commit(store, {operation_id: String(request.operation_id), expected_provider_revision: head.provider_revision,
    next_projection: next, events: [{schema_version: RECEIPT_SCHEMA, kind: request.operation, goal_id: goalId, operation_id: request.operation_id}], receipts: [{...command.identity, result}]});
  return replayWithCurrentProjection(store, committed, goalId);
}

export async function configureGoalAcceptance(store: AuthorityStore, value: JsonObject): Promise<JsonObject> {
  const request = mutationRequest(value, false);
  acceptanceRequire(request.disable !== true || request.document === null, "legacy disable requires document:null");
  const command = receiptFor(request, "configure");
  const replay = await command.receipt.read(store);
  if (replay) return replayWithCurrentProjection(store, await configureReceiptReadback(store, request, replay), String(request.goal_id));
  const observation = await command.receipt.observe(store);
  if (observation.kind === "receipt") {
    return replayWithCurrentProjection(store, await configureReceiptReadback(store, request, observation.result), String(request.goal_id));
  }
  if (observation.authority.status !== "loaded") return source(store, {...current(observation.authority, request)});
  const document = request.document === null ? null : resolveGoalAcceptanceDocument(observation.authority.head, String(request.goal_id), request.document);
  let admission = request;
  if (request.review_context_digest !== undefined && observation.authority.status === "loaded") {
    acceptanceTodos(observation.authority.head, String(request.goal_id));
    if (document === null || reviewContext(observation.authority.head, String(request.goal_id), document)
        !== request.review_context_digest) return source(store, {
      ...failure("goal_acceptance_review_context_mismatch", "The reviewed work or acceptance configuration changed."),
      status: "conflict", current_provider_revision: observation.authority.provider_revision});
    admission = {...request, expected_provider_revision: observation.authority.provider_revision};
  }
  const head = current(observation.authority, admission);
  if (!loaded(head)) return source(store, head);
  const previous = readGoalAcceptance(head.head, String(request.goal_id));
  let state: AcceptanceState | null = previous;
  if (document) {
    // Historical receipts above remain replayable; new configurations must make
    // the blast radius explicit, including updates to legacy contracts.
    if (document.scope === undefined) return source(store, failure("goal_acceptance_scope_required",
      "Select goal for Goal-only checks, selected_work with todo_ids, or all_advancement before configuring acceptance."));
    const todos = acceptanceTodos(head.head, String(request.goal_id));
    if (document.scope?.kind === "selected_work") for (const todoId of document.scope.todo_ids) {
      const todo = todos.get(todoId);
      acceptanceRequire(todo && todo.role === "agent" && (todo.task_class == null || todo.task_class === "advancement_task"),
        "acceptance scope must reference existing Agent advancement work");
    }
    const revision = readGoalAcceptanceAuthority(head.head, String(request.goal_id)).configuration_revision + 1;
    acceptanceRequire(Number.isSafeInteger(revision), "acceptance revision exhausted");
    const bindings = document.bindings.map(binding => {
      const todo = todos.get(binding.todo_id);
      acceptanceRequire(todo && todo.role === "agent" && (todo.task_class == null || todo.task_class === "advancement_task"),
        "acceptance binding must reference existing Agent advancement work");
      return {...binding, todo_semantic_digest: goalAcceptanceTodoDigest(todo), revision, confirmed_by: "owner" as const};
    });
    // Removing the optional oracle withdraws its current receipt. The immutable
    // operation journal retains that evidence; older readers can then consume
    // the ordinary contract without understanding the optional result fields.
    const previousVerification = previous?.verification ?? null;
    const verification = !document.criteria.some(criterion => criterion.oracle !== undefined)
      && previousVerification?.results.some(result => result.oracle_evidence !== undefined)
      ? null : previousVerification;
    const fields = {revision, digest: canonicalAuthoritySha256(document),
      document, bindings, verification};
    const goalRef = requestGoalRef(request);
    state = {schema_version: GOAL_ACCEPTANCE_SCHEMA, owner_goal_ref: goalRef, ...fields};
  } else state = null;
  return commit(store, request, head, state, command, "configure");
}

/** Host adapter only: results must come from actual execution at this provider
 * revision, never an agent-supplied accepted flag. This provides Goal readback;
 * Todo completion needs its own fresh execution and atomic completion CAS. */
export async function commitGoalAcceptanceVerification(store: AuthorityStore, value: JsonObject): Promise<JsonObject> {
  const request = mutationRequest(value, true);
  acceptanceRequire(Number.isSafeInteger(request.revision) && Number(request.revision) > 0 &&
    typeof request.contract_digest === "string" && BARE_SHA256_PATTERN.test(request.contract_digest), "invalid verification contract basis");
  const todoId = request.todo_id == null ? null : requireAuthorityStoreId(request.todo_id, "verification todo_id");
  const results = normalizeAcceptanceResults(request.results);
  const command = receiptFor(request, "verify");
  const replay = await command.receipt.read(store);
  if (replay) return replayWithCurrentProjection(store, replay, String(request.goal_id));
  const observation = await command.receipt.observe(store);
  if (observation.kind === "receipt") {
    return replayWithCurrentProjection(store, observation.result, String(request.goal_id));
  }
  const head = current(observation.authority, request);
  if (!loaded(head)) return source(store, head);
  const goalId = String(request.goal_id);
  const state = readGoalAcceptance(head.head, goalId);
  acceptanceRequire(state, "no executable checks are configured");
  if (state.revision !== request.revision || state.digest !== request.contract_digest) return source(store,
    failure("goal_acceptance_contract_stale", "acceptance contract changed while validation ran"));
  let criterionIds = state.document.criteria.map(item => item.id);
  if (todoId !== null) {
    const task = acceptanceTask(todoId, acceptanceTodos(head.head, goalId).get(todoId), state);
    acceptanceRequire(task.state === "ready", task.reason_code);
    criterionIds = task.criterion_ids;
  }
  normalizeAcceptanceResults(results, criterionIds);
  validateOracleResults(state.document.criteria, results);
  const verification: AcceptanceVerification = {operation_id: String(request.operation_id),
    contract_revision: state.revision, contract_digest: state.digest, todo_id: todoId,
    work_digest: goalAcceptanceWorkDigest(head.head, goalId, state.document.scope), results};
  // A previous ACK for failure must not silence a regression after a pass.
  // Anchor only the affected checks to the intervening pass. Repeated failed
  // verification operations must keep the same checkpoint.
  const prior = state.verification;
  if (head.head.goal_outcomes && todoId === null && prior?.todo_id === null &&
      prior.contract_revision === state.revision && prior.work_digest === verification.work_digest) {
    const passed = new Set(prior.results.filter(row => row.passed).map(row => row.criterion_id));
    const refs = new Map<string, string>();
    for (const {criterion_id: id, passed: ok} of results) {
      if (ok) continue;
      if (passed.has(id)) refs.set(id, canonicalAuthoritySha256([prior.operation_id, id]));
      else if (prior.regression_refs && Object.hasOwn(prior.regression_refs, id)) refs.set(id, prior.regression_refs[id]!);
    }
    if (refs.size) verification.regression_refs = Object.fromEntries(refs);
  }
  return commit(store, request, head, {...state, verification}, command, "verify");
}

function lifecycleRequest(value: unknown): {
  request: JsonObject;
  transition: GoalAcceptanceLifecycleTransition;
} {
  const request = canonicalAuthorityObject(value, "goal acceptance lifecycle request");
  acceptanceKeys(request, ["goal_id", "operation_id", "actor_agent_id", "transition"], ["runtime_root"]);
  acceptanceRequire(request.actor_agent_id === null,
    "goal acceptance lifecycle transition requires the trusted source owner");
  const goalId = requireAuthorityStoreId(request.goal_id, "goal_id");
  acceptanceText(request.operation_id, "goal acceptance lifecycle operation id", 256);
  const transition = parseGoalAcceptanceLifecycleTransition(request.transition);
  const refs = transition.kind === "activate_successor"
    ? [transition.retired_goal_ref, transition.goal_ref] : [transition.goal_ref];
  acceptanceRequire(refs.every(goalRef => goalRef.goal_id === goalId),
    "goal acceptance lifecycle transition changed the Goal alias");
  return {request, transition};
}

function lifecycleReceiptFor(request: JsonObject, transition: GoalAcceptanceLifecycleTransition) {
  const identity = {
    schema_version: LIFECYCLE_RECEIPT_SCHEMA,
    operation_id: String(request.operation_id),
    goal_id: String(request.goal_id),
    request_sha256: canonicalAuthoritySha256({transition}),
  };
  const receipt = new CoordinationCommandReceipt({
    result_schema: RESULT_SCHEMA,
    identity,
    failure,
    decode: original => {
      const fields = canonicalAuthorityObject(original.result, "goal acceptance lifecycle result");
      acceptanceRequire(typeof fields.changed === "boolean",
        "goal acceptance lifecycle receipt omitted its change decision");
      return {fields, changed: fields.changed};
    },
  });
  return {identity, receipt};
}

type LifecyclePlan =
  | Readonly<{
      kind: "commit";
      lifecycle: GoalAcceptanceLifecycle;
      acceptance: JsonObject | null;
    }>
  | Readonly<{kind: "no_change"; lifecycle: GoalAcceptanceLifecycle}>
  | Readonly<{kind: "failure"; reason_code: string; reason: string}>;

function lifecycleMismatch(reason: string): LifecyclePlan {
  return {kind: "failure", reason_code: "goal_acceptance_goal_instance_mismatch", reason};
}

function planLifecycleTransition(
  head: JsonObject,
  goalId: string,
  transition: GoalAcceptanceLifecycleTransition,
): LifecyclePlan {
  const current = readGoalAcceptanceLifecycle(head, goalId);
  if (transition.kind === "bind_existing") {
    if (current === null) {
      const acceptance = readGoalAcceptance(head, goalId);
      return {
        kind: "commit",
        lifecycle: {
          schema_version: GOAL_ACCEPTANCE_LIFECYCLE_SCHEMA,
          state: "active",
          goal_ref: transition.goal_ref,
        },
        acceptance: acceptance === null
          ? readGoalAcceptanceAuthority(head, goalId).configuration_revision === 0 ? null
            : clearedGoalAcceptance(readGoalAcceptanceAuthority(head, goalId).configuration_revision, transition.goal_ref)
          : bindGoalAcceptanceStateOwner(acceptance, transition.goal_ref),
      };
    }
    if (!sameExactGoalRef(current.goal_ref, transition.goal_ref)) {
      return lifecycleMismatch("Canonical acceptance is already bound to another Goal instance.");
    }
    return current.state === "active"
      ? {kind: "no_change", lifecycle: current}
      : {kind: "failure", reason_code: "goal_acceptance_goal_retiring",
        reason: "A retiring Goal instance cannot be rebound as active."};
  }
  if (current === null) {
    if (transition.kind === "reconcile_recreated") {
      const acceptance = readGoalAcceptance(head, goalId);
      return {
        kind: "commit",
        lifecycle: {
          schema_version: GOAL_ACCEPTANCE_LIFECYCLE_SCHEMA,
          state: "active",
          goal_ref: transition.goal_ref,
        },
        acceptance: acceptance === null
          ? readGoalAcceptanceAuthority(head, goalId).configuration_revision === 0 ? null
            : clearedGoalAcceptance(readGoalAcceptanceAuthority(head, goalId).configuration_revision, transition.retired_goal_ref)
          : bindGoalAcceptanceStateOwner(acceptance, transition.retired_goal_ref),
      };
    }
    return {kind: "failure", reason_code: "goal_acceptance_lifecycle_unbound",
      reason: "Bind the existing Goal instance before changing its acceptance lifecycle."};
  }
  readGoalAcceptanceAuthority(head, goalId);
  if (transition.kind === "retire") {
    if (!sameExactGoalRef(current.goal_ref, transition.goal_ref)) {
      return lifecycleMismatch("Only the active Goal instance can begin retirement.");
    }
    return current.state === "retiring"
      ? {kind: "no_change", lifecycle: current}
      : {kind: "commit", lifecycle: {...current, state: "retiring"},
        acceptance: readGoalAcceptance(head, goalId)};
  }
  if (transition.kind === "reconcile_recreated"
      && sameExactGoalRef(current.goal_ref, transition.goal_ref)) {
    return {kind: "no_change", lifecycle: current};
  }
  if (current.state !== "retiring"
      || !sameExactGoalRef(current.goal_ref, transition.retired_goal_ref)) {
    return lifecycleMismatch("Goal acceptance successor activation requires its exact retiring predecessor.");
  }
  return {
    kind: "commit",
    lifecycle: {
      schema_version: GOAL_ACCEPTANCE_LIFECYCLE_SCHEMA,
      state: "active",
      goal_ref: transition.goal_ref,
    },
    acceptance: readGoalAcceptance(head, goalId),
  };
}

export async function transitionGoalAcceptanceLifecycle(
  store: AuthorityStore,
  value: JsonObject,
): Promise<JsonObject> {
  const {request, transition} = lifecycleRequest(value);
  const goalId = String(request.goal_id);
  const command = lifecycleReceiptFor(request, transition);
  const replay = await command.receipt.read(store);
  if (replay) return replayWithCurrentProjection(store, replay, goalId);
  const observation = await command.receipt.observe(store);
  if (observation.kind === "receipt") {
    return replayWithCurrentProjection(store, observation.result, goalId);
  }
  if (observation.authority.status !== "loaded") return source(store, {...observation.authority});
  acceptanceTodos(observation.authority.head, goalId);
  const plan = planLifecycleTransition(observation.authority.head, goalId, transition);
  if (plan.kind === "failure") return source(store, failure(plan.reason_code, plan.reason));
  const next: JsonObject = {...observation.authority.head, goal_acceptance_lifecycle: plan.lifecycle};
  if (plan.kind === "commit" && plan.acceptance !== null) next.goal_acceptance = plan.acceptance;
  if (plan.kind === "commit" && readGoalAcceptanceLifecycle(observation.authority.head, goalId) === null) {
    // Legacy declarations follow the same initial source binding as checks.
    // Historical recreation binds them to the retired owner, never its successor.
    const initialOwner = transition.kind === "bind_existing" ? transition.goal_ref
      : transition.kind === "reconcile_recreated" ? transition.retired_goal_ref : null;
    if (initialOwner !== null) {
      const outcomes = bindGoalOutcomesStateOwner(observation.authority.head, goalId, initialOwner);
      if (outcomes !== null) next.goal_outcomes = serializeGoalOutcomes(outcomes);
      const existingTree = readGoalAcceptanceTree(observation.authority.head, goalId);
      if (existingTree !== null) next.goal_acceptance_tree = bindGoalAcceptanceTreeOwner(existingTree, initialOwner);
    }
  }
  const result = {
    goal_id: goalId,
    operation_id: request.operation_id,
    changed: plan.kind === "commit",
    goal_acceptance_lifecycle: plan.lifecycle,
    goal_acceptance_contract: projectGoalAcceptance(next, goalId),
  };
  const committed = await command.receipt.commit(store, {
    operation_id: String(request.operation_id),
    expected_provider_revision: observation.authority.provider_revision,
    next_projection: next,
    events: plan.kind === "commit" ? [{
      schema_version: LIFECYCLE_RECEIPT_SCHEMA,
      kind: `goal_acceptance_lifecycle_${transition.kind}`,
      goal_id: goalId,
      operation_id: request.operation_id,
      goal_ref: plan.lifecycle.goal_ref,
      state: plan.lifecycle.state,
    }] : [],
    receipts: [{...command.identity, result}],
  });
  return replayWithCurrentProjection(store, committed, goalId);
}

/** Private readback. Only goal_acceptance_contract is safe to project publicly. */
export async function inspectGoalAcceptance(
  store: AuthorityStore,
  goalId: string,
  todoId?: string,
  goalRef?: WireExactGoalRef,
  includeWorkDetails = true,
  agentId?: string,
  registeredAgents?: unknown,
  contextAgentId?: string,
): Promise<JsonObject> {
  const head = await store.loadAuthority();
  if (head.status !== "loaded") return source(store, {...head});
  const lifecycle = readGoalAcceptanceLifecycle(head.head, goalId);
  if (lifecycle !== null) {
    acceptanceRequire(goalRef !== undefined, "exact Goal acceptance inspection requires goal_ref");
    acceptanceRequire(sameExactGoalRef(lifecycle.goal_ref, goalRef),
      "goal acceptance inspection belongs to another Goal instance");
  } else {
    acceptanceRequire(goalRef === undefined || goalRef.goal_id === goalId,
      "goal acceptance inspection Goal identity mismatch");
  }
  const todos = acceptanceTodos(head.head, goalId);
  const authority = readGoalAcceptanceAuthority(head.head, goalId);
  const state = authority.kind === "legacy" ? authority.state
    : authority.owner_matches && authority.lifecycle.state === "active" ? authority.state : null;
  const tasks = [...todos.entries()].filter(([key]) => todoId === undefined || key === todoId).map(([key, todo]) => ({
    todo_semantic_digest: goalAcceptanceTodoDigest(todo),
    ...(state ? acceptanceTask(key, todo, state)
      : {todo_id: key, state: "unbound", criterion_ids: [], applicable: false}),
  }));
  const contract = new GoalAcceptanceRead(head.head, goalId).contract(registeredAgents, {
    inspectTree: includeWorkDetails && todoId === undefined && contextAgentId === undefined,
  });
  const context = !includeWorkDetails && contextAgentId !== undefined
    ? outcomeContextNavigation(head.head, goalId, contextAgentId, todoId ?? null, contract) : null;
  if (context && (!Array.isArray(registeredAgents) || !registeredAgents.includes(contextAgentId))) {
    context.coverage_complete = false;
    context.limitations = [...context.limitations as string[], "context_agent_unavailable"];
    context.suggested_outcome_ids = ((contract.outcome_requirements as JsonObject).outcomes as JsonObject[]).map(o => o.id);
  }
  return source(store, {status: "loaded", provider_revision: head.provider_revision,
    revision: state?.revision ?? null, contract_digest: state?.digest ?? null,
    contract: state ? state.document : null, tasks,
    ...(todoId === undefined || !includeWorkDetails ? {} : {todo: todos.get(todoId) ?? null,
      completion_requirements: acceptanceCompletionRequirements(head.head, goalId, todoId)}),
    ...(agentId === undefined || currentGoalObjective(head.head) === null ? {} : {objective_work_digest: goalObjectiveWorkDigest(head.head, agentId),
      goal_objective_guard: goalObjectiveWorkGuard(head.head, agentId)}),
    ...(context === null ? {} : {outcome_context: {...context, provider_revision: head.provider_revision}}),
    ...(agentId === undefined ? {} : {planning_requirements: outcomePlanningReadback(contract, agentId)}),
    goal_acceptance_contract: contract});
}

export function matchesTreeRunPlan(
  document: JsonObject,
  tree: Pick<AcceptanceTreeState, "digest" | "revision">,
  cold: boolean,
  goalInstanceId: string | null,
): boolean {
  return document.expected_goal_instance_id === goalInstanceId &&
    document.auto_bootstrap === cold &&
    document.expected_tree_digest === tree.digest &&
    document.expected_tree_revision === tree.revision;
}

export async function mutateGoalAcceptanceTree(
  store: AuthorityStore,
  value: JsonObject,
): Promise<JsonObject> {
  const request = canonicalAuthorityObject(value, "acceptance tree mutation request");
  acceptanceKeys(
    request,
    [...REQUEST_FIELDS, "tree_operation", "document"],
    [...LOCAL_FIELDS, "goal_ref", "source_objective", "run_workspaces"],
  );
  for (const key of ["goal_id", "operation_id", "expected_provider_revision"]) {
    requireAuthorityStoreId(request[key], key);
  }
  const treeOp = request.tree_operation;
  acceptanceRequire(
    treeOp === "bootstrap" ||
      treeOp === "evolve" ||
      treeOp === "evaluate" ||
      treeOp === "run_commit" ||
      treeOp === "resolve_owner_gate",
    "unsupported AcceptanceTree operation",
  );
  const actor = request.actor_agent_id;
  acceptanceRequire(
    actor === null || (typeof actor === "string" && actor.trim().length > 0),
    "AcceptanceTree actor must be null (local owner) or a registered Agent id",
  );
  const treeAuthorityRequire: (condition: unknown, message: string) => asserts condition = (
    condition,
    message,
  ) => {
    if (!condition) throw new AcceptanceTreeValidationError(message);
  };
  if (treeOp === "resolve_owner_gate") {
    treeAuthorityRequire(
      actor === null,
      "resolving an AcceptanceTree Owner Gate requires the local Goal owner",
    );
  }
  acceptanceRequire(
    request.dry_run === undefined || typeof request.dry_run === "boolean",
    "dry_run must be boolean",
  );

  // Local workspace locations are transport context, never receipt content.
  const { source_objective: _sourceObj, run_workspaces, ...intent } = request;
  const command = receiptFor(intent, "tree");
  const replay = await command.receipt.read(store);
  const goalId = String(request.goal_id);
  if (replay) return replayWithCurrentProjection(store, replay, goalId);
  const observation = await command.receipt.observe(store);
  if (observation.kind === "receipt") {
    return replayWithCurrentProjection(store, observation.result, goalId);
  }
  const head = current(observation.authority, request);
  if (!loaded(head)) return source(store, head);

  const goalRef = requestGoalRef(request);
  const existingTree = readGoalAcceptanceTree(head.head, goalId);
  const rawDoc = request.document ?? {};
  treeAuthorityRequire(
    rawDoc !== null && typeof rawDoc === "object" && !Array.isArray(rawDoc),
    "AcceptanceTree document must be a JSON object",
  );
  const doc = canonicalAuthorityObject(rawDoc, "acceptance tree document");

  let nextTree: AcceptanceTreeState;
  let evolutionStatus: "applied" | "owner_gate_required" = "applied";
  let violations: readonly JsonObject[] = [];
  let executionReceipt: JsonObject | null = null;

  const resolveGoalObjectiveText = (): string => {
    const currentObj = currentGoalObjective(head.head)?.revisions.at(-1)?.objective;
    const rootIntentObj = (
      (head.head.shared_goal_intent as JsonObject | undefined)?.root_intent as
        | JsonObject
        | undefined
    )?.objective;
    const fallbackObj =
      typeof request.source_objective === "string" && request.source_objective.trim()
        ? request.source_objective.trim()
        : request.source_objective && typeof request.source_objective === "object"
          ? projectCoreGoal(request.source_objective).objective
          : null;
    const resolvedObjective =
      typeof doc.objective === "string" && doc.objective.trim()
        ? doc.objective.trim()
        : typeof currentObj === "string" && currentObj.trim()
          ? currentObj.trim()
          : typeof rootIntentObj === "string" && rootIntentObj.trim()
            ? rootIntentObj.trim()
            : fallbackObj;
    treeAuthorityRequire(
      typeof resolvedObjective === "string" && resolvedObjective.trim().length > 0,
      "bootstrap-tree requires an objective string or existing Goal objective",
    );
    return resolvedObjective;
  };

  if (treeOp === "bootstrap") {
    const allowedBootstrapKeys = new Set([
      "objective",
      "gates",
      "metrics",
      "sealed_holdout_ref",
      "workspace_provider",
    ]);
    for (const key of Object.keys(doc)) {
      treeAuthorityRequire(
        allowedBootstrapKeys.has(key),
        "bootstrap-tree document contains an unsupported top-level field; allowed fields: objective, gates, metrics, sealed_holdout_ref, workspace_provider",
      );
    }
    if (doc.gates !== undefined) {
      treeAuthorityRequire(
        Array.isArray(doc.gates),
        "bootstrap-tree 'gates' must be an array",
      );
    }
    if (doc.metrics !== undefined) {
      treeAuthorityRequire(
        Array.isArray(doc.metrics),
        "bootstrap-tree 'metrics' must be an array",
      );
    }
    if (doc.workspace_provider !== undefined) {
      treeAuthorityRequire(
        doc.workspace_provider === "local_git_worktree" ||
          doc.workspace_provider === "explicit_opt_in_sandbox",
        "bootstrap-tree 'workspace_provider' must be 'local_git_worktree' or 'explicit_opt_in_sandbox'",
      );
    }
    if (existingTree !== null && actor !== null) {
      const detail = "AcceptanceTree already exists. Inspect it first. Use evolve-tree with update_gates for an existing gate or append_gates for a new one. Replacing a configured command requires owner approval.";
      return source(store, {
        ...failure("acceptance_tree_already_initialized", detail),
        error_detail: detail,
      });
    }
    const resolvedObjective = resolveGoalObjectiveText();
    const explicitOwnerDefinition =
      actor === null && (doc.gates !== undefined || doc.metrics !== undefined);
    const bootstrapped = bootstrapAcceptanceTree({
      goal_id: goalId,
      objective: resolvedObjective,
      owner_goal_ref: goalRef,
      gates: Array.isArray(doc.gates) ? doc.gates : undefined,
      metrics: Array.isArray(doc.metrics) ? doc.metrics : undefined,
      sealed_holdout_ref:
        doc.sealed_holdout_ref === undefined
          ? undefined
          : (doc.sealed_holdout_ref as string | null),
      workspace_provider:
        doc.workspace_provider === "explicit_opt_in_sandbox"
          ? "explicit_opt_in_sandbox"
          : "local_git_worktree",
      default_origin: explicitOwnerDefinition ? "owner" : "cold_start",
    });
    nextTree =
      existingTree === null
        ? bootstrapped
        : { ...bootstrapped, revision: existingTree.revision + 1 };
  } else if (treeOp === "evolve") {
    treeAuthorityRequire(
      existingTree !== null,
      "AcceptanceTree is not initialized; run bootstrap-tree first",
    );
    const outcome = evolveAcceptanceTree(
      existingTree,
      doc as AcceptanceTreeEvolutionPatch,
      actor as string | null,
    );
    nextTree = outcome.tree;
    evolutionStatus = outcome.status;
    violations = outcome.violations;
  } else if (treeOp === "evaluate") {
    treeAuthorityRequire(
      existingTree !== null,
      "AcceptanceTree is not initialized; run bootstrap-tree first",
    );
    treeAuthorityRequire(
      !Array.isArray(doc.metric_readings) || !doc.metric_readings.some(row =>
        row !== null && typeof row === "object" && Object.hasOwn(row, "measurement_program_digest")),
      "Only run-tree can supply a measurement program digest",
    );
    const manual = doc as AcceptanceTreeEvaluationInput;
    const pinnedGates = new Set(existingTree.gates.filter(g => g.validation_files).map(g => g.id));
    const protectedMetrics = existingTree.metrics.filter(m =>
      m.validation_files || m.prerequisite_gate_ids.some(id => pinnedGates.has(id)));
    treeAuthorityRequire(
      !(Array.isArray(manual.gate_results) && manual.gate_results.some(g => pinnedGates.has(g?.gate_id))) &&
      !(Array.isArray(manual.metric_readings) && manual.metric_readings.some(r =>
        protectedMetrics.some(m => m.id === r?.metric_id))),
      "Use run-tree to evaluate pinned gates and metrics",
    );
    nextTree = evaluateAcceptanceTree(existingTree, manual);
  } else if (treeOp === "run_commit") {
    let baseTree = existingTree;
    let autoBootstrapped = false;
    if (baseTree === null) {
      treeAuthorityRequire(
        doc.auto_bootstrap === true,
        "AcceptanceTree is not initialized; pass auto_bootstrap or run bootstrap-tree first",
      );
      baseTree = bootstrapAcceptanceTree({
        goal_id: goalId,
        objective: resolveGoalObjectiveText(),
        owner_goal_ref: goalRef,
      });
      autoBootstrapped = true;
    }
    // The digest describes the contract. A peer verdict advances only the
    // revision, and a cold plan must never attach to a peer-created tree.
    if (!matchesTreeRunPlan(doc, baseTree, existingTree === null, goalRef?.goal_instance_id ?? null)) {
      return source(
        store,
        failure(
          "acceptance_tree_digest_mismatch",
          "AcceptanceTree changed while verification leaves were running; reload and rerun.",
        ),
      );
    }
    const hasObservations =
      (Array.isArray(doc.gate_results) && doc.gate_results.length > 0) ||
      (Array.isArray(doc.metric_readings) && doc.metric_readings.length > 0) ||
      (Array.isArray(doc.external_attestations) && doc.external_attestations.length > 0);
    executionReceipt = {
      auto_bootstrapped: autoBootstrapped,
      candidate_ref: typeof doc.candidate_ref === "string" ? doc.candidate_ref : null,
      executed_gate_ids: Array.isArray(doc.executed_gate_ids) ? doc.executed_gate_ids : [],
      executed_metric_ids: Array.isArray(doc.executed_metric_ids) ? doc.executed_metric_ids : [],
      attested_pack_ids: Array.isArray(doc.attested_pack_ids) ? doc.attested_pack_ids : [],
    };
    // Every fresh attempt verifies under the writer. Receipt replay above
    // remains independent of today's workspace and its current version.
    let evaluation = doc as AcceptanceTreeEvaluationInput;
    if (baseTree.gates.some(g => g.validation_files) || baseTree.metrics.some(m => m.validation_files)) {
      const roots = canonicalAuthorityObject(run_workspaces, "run workspaces");
      const {requireRunFiles} = await import("./acceptance_tree_runner.ts");
      const {snapshots, inputs} = await requireRunFiles(baseTree, evaluation, roots.candidate, roots.baseline);
      if (snapshots.length) {
        const alias = evaluation.candidate_ref;
        treeAuthorityRequire(typeof alias === "string" && alias.trim() && alias.length <= 160 && !alias.includes("\0") &&
          [...(evaluation.gate_results ?? []), ...(evaluation.metric_readings ?? [])]
            .every(row => row.candidate_ref === alias), "Snapshot runs require one candidate");
        const candidate_ref = "snapshot:" + canonicalAuthoritySha256({alias: alias.trim(), inputs});
        evaluation = {...evaluation, candidate_ref,
          gate_results: evaluation.gate_results?.map(row => ({...row, candidate_ref})),
          metric_readings: evaluation.metric_readings?.map(row => ({...row, candidate_ref}))};
        executionReceipt.snapshot_candidate_ref = candidate_ref;
        executionReceipt.input_snapshots = snapshots;
        executionReceipt.source_tree_digest = baseTree.digest;
        executionReceipt.source_tree_revision = baseTree.revision;
      }
    }
    nextTree = hasObservations ? evaluateAcceptanceTree(baseTree, evaluation) : baseTree;
  } else {
    treeAuthorityRequire(
      existingTree !== null,
      "AcceptanceTree is not initialized",
    );
    const decision = doc.decision;
    treeAuthorityRequire(
      decision === "approve" || decision === "reject",
      "resolve_owner_gate requires decision: 'approve' | 'reject'",
    );
    nextTree = resolveAcceptanceTreeOwnerGate(existingTree, decision);
  }

  const next: JsonObject = { ...head.head, goal_acceptance_tree: nextTree };
  if (goalRef !== null && readGoalAcceptanceLifecycle(head.head, goalId) === null) {
    const plan = planLifecycleTransition(head.head, goalId, {
      kind: "bind_existing",
      goal_ref: goalRef,
    });
    if (plan.kind === "failure") {
      return source(store, failure(plan.reason_code, plan.reason));
    }
    next.goal_acceptance_lifecycle = plan.lifecycle;
    if (plan.kind === "commit" && plan.acceptance !== null) {
      next.goal_acceptance = plan.acceptance;
    }
    next.goal_acceptance_tree = bindGoalAcceptanceTreeOwner(nextTree, goalRef);
  }

  const result: JsonObject = {
    goal_id: goalId,
    operation_id: request.operation_id,
    tree_evolution_status: evolutionStatus,
    ...(executionReceipt !== null ? { tree_execution_receipt: executionReceipt } : {}),
    ...(evolutionStatus === "owner_gate_required"
      ? {
          reason_code: "acceptance_tree_relaxation_requires_owner_gate",
          violations,
        }
      : {}),
    goal_acceptance_contract: projectGoalAcceptance(next, goalId),
  };

  if (request.dry_run === true) {
    return source(store, {
      status: "planned",
      changed: false,
      dry_run: true,
      provider_revision: head.provider_revision,
      ...result,
    });
  }

  const committed = await command.receipt.commit(store, {
    operation_id: String(request.operation_id),
    expected_provider_revision: head.provider_revision,
    next_projection: next,
    events: [
      {
        schema_version: RECEIPT_SCHEMA,
        kind: `goal_acceptance_tree_${String(treeOp)}`,
        goal_id: goalId,
        operation_id: request.operation_id,
        revision: nextTree.revision,
        digest: nextTree.digest,
        tree_evolution_status: evolutionStatus,
      },
    ],
    receipts: [{ ...command.identity, result: { ...result, goal_acceptance_contract: {} } }],
  });
  return replayWithCurrentProjection(store, committed, goalId);
}

async function local(
  value: unknown,
  kind:
    | "inspect"
    | "configure"
    | "verify"
    | "lifecycle"
    | "refine"
    | "handoff"
    | "objective"
    | "tree",
): Promise<JsonObject> {
  let store: AuthorityStore | undefined;
  try {
    const request = canonicalAuthorityObject(value, "local acceptance request");
    const root = requireAuthorityStoreId(request.runtime_root, "runtime_root");
    acceptanceRequire(isAbsolute(root), "runtime_root must be absolute");
    const goalId = requireAuthorityStoreId(request.goal_id, "goal_id");
    const run = async () => {
      store = await openLocalAuthorityStore(root, goalId);
      if (kind === "inspect") {
        acceptanceRequire(request.include_work_details === undefined || typeof request.include_work_details === "boolean",
          "include_work_details must be boolean");
        return inspectGoalAcceptance(store, goalId,
          request.todo_id == null ? undefined : requireAuthorityStoreId(request.todo_id, "todo_id"),
          request.goal_ref === undefined ? undefined : parseWireExactGoalRef(request.goal_ref, "acceptance request goal_ref"),
          request.include_work_details !== false,
          request.agent_id === undefined ? undefined : requireAuthorityStoreId(request.agent_id, "agent_id"),
          request.registered_agents,
          request.context_agent_id === undefined ? undefined : requireAuthorityStoreId(request.context_agent_id, "context_agent_id"));
      }
      if (kind === "configure") return configureGoalAcceptance(store, request);
      if (kind === "refine") return refineGoalAcceptanceOutcome(store, request);
      if (kind === "handoff") return handoffGoalAcceptanceOutcomes(store, request);
      if (kind === "objective") return updateGoalObjective(store, request);
      if (kind === "tree") return mutateGoalAcceptanceTree(store, request);
      return kind === "verify"
        ? commitGoalAcceptanceVerification(store, request)
        : transitionGoalAcceptanceLifecycle(store, request);
    };
    const result = kind === "inspect" ? await run() : await withCanonicalWriter(root, goalId, request.dry_run === true, run);
    if (!result.goal_acceptance_contract || (kind === "inspect" && request.include_work_details === false)) return result;
    return {...result, goal_acceptance_contract: withOutcomeCheckEvidence(result.goal_acceptance_contract as JsonObject)};
  } catch (error) {
    // Preserve the canonical task guard's diagnosis on exact private reads.
    // An unbound/stale task must never look like an absent contract eligible
    // for independent validation, or an authority that needs re-promotion.
    const taskReason = kind === "inspect" && error instanceof AuthorityStoreProtocolError
      && ["goal_acceptance_unbound", "goal_acceptance_stale"].includes(error.message)
      ? error.message : null;
    const providerFailure = localAuthorityOpenFailure(error);
    const result = {...failure(taskReason ?? (error instanceof AuthorityStoreProtocolError ? "goal_acceptance_invalid_request" : "goal_acceptance_effect_failed"),
      error instanceof Error ? error.message : "acceptance effect failed"),
      ...(error instanceof GoalOutcomeValidationError ||
      error instanceof AcceptanceTreeValidationError
        ? {error_detail: error.message}
        : {}),
      // Fixed, typed guidance survives the public CLI's exception redaction;
      // never forward arbitrary provider/IO exception messages as error_detail.
      ...(providerFailure.reason_code === "local_authority_provider_unavailable" ? {
        error_detail: "PostgreSQL authority requires a service-owned store factory, which this local Goal acceptance entrypoint does not supply. " +
          "Use a host supplying that factory; this local entrypoint supports File/SQLite. This refusal does not authorize switching providers.",
      } : {}),
      decision_read_from_provider: false, legacy_fallback_used: false, ...providerFailure};
    return store ? {...result, source_authority: authorityStoreSourceAuthority(store)} : result;
  }
}
export async function inspectLocalGoalAcceptance(value: unknown): Promise<JsonObject> {
  return local(value, "inspect");
}
export async function commitLocalGoalAcceptance(value: unknown): Promise<JsonObject> {
  return local(value, "configure");
}
export async function commitLocalGoalAcceptanceVerification(value: unknown): Promise<JsonObject> {
  return local(value, "verify");
}
export async function commitLocalGoalAcceptanceLifecycleTransition(value: unknown): Promise<JsonObject> {
  return local(value, "lifecycle");
}

export async function refineLocalGoalAcceptanceOutcome(value: unknown): Promise<JsonObject> {
  return local(value, "refine");
}
export async function updateLocalGoalObjective(value: unknown): Promise<JsonObject> {
  return local(value, "objective");
}

export async function handoffLocalGoalAcceptanceOutcomes(value: unknown): Promise<JsonObject> {
  return local(value, "handoff");
}
export async function mutateLocalGoalAcceptanceTree(value: unknown): Promise<JsonObject> {
  return local(value, "tree");
}
