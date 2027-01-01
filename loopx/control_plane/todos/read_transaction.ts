/** Canonical provider IO and full-source summaries share one read transaction. */
import type {JsonObject} from "../effect_program.ts";
import {requireBoolean, requireJsonObject, requireNonEmptyString} from "../runtime_decode.ts";
import {EffectRuntimeRequestError} from "../effect_runtime_errors.ts";
import {readCanonicalSnapshotInProcess} from "../coordination/canonical_snapshot_page.ts";
import {evaluateTodoContractDiagnostics} from "./authoring_scope.ts";
import {leaseIsActive} from "../work_items/task_lease_record.ts";
import {readLocalCoordinationTodoSource} from "../coordination/local_authority_read.ts";
import {LOCAL_COORDINATION_TODO_SNAPSHOT_PAGE_REQUEST_SCHEMA,
  LOCAL_COORDINATION_TODO_LIST_RESULT_SCHEMA} from "../coordination/coordination_state_contract.generated.ts";
import {includeTodoAcceptance, projectCompletionEvidence, projectCanonicalTodoFields, selectTodoReadFields, projectTodoReadGroup, TODO_READ_RESULT} from "./read_projection.ts";
import {id, canonicalTodoReadItems, structureCanonicalTodo} from "./read_codec.ts";
import {normalizeTodoSuperviseRecommendation} from "./supervise_plan.ts";
import {compactTodoReadSummary, compactThinTodoRead, compactTodoQueueSummary, todoReadProjectionContract} from "./read_presentation.ts";
import {projectTodoContextPage, SUMMARY_SOURCES, PLANNING_SOURCES} from "./context_projection.ts";
import {SOURCE_KEYS as RESUME_SOURCES} from "./resume_planning.ts";
import {sealProjectionEnvelope, PROJECTION_ENVELOPE_SEAL_REQUEST} from "../projection_envelope.ts";
import {canonicalAuthoritySha256, canonicalAuthorityJson, requireAuthorityStoreId} from "../coordination/authority_store_codec.ts";
import {indexCoordinationProjection} from "../coordination/coordination_projection.ts";
import {decodeTodoReadSource} from "./read_codec.ts";
import {projectTodoQuotaPlanning} from "./quota_selection.ts";
import {continuationInventory} from "../work_items/planning_inventory.ts";
import {executionHolds} from "../work_items/execution_preparation.ts";
import {matchesObservedLeaseWorkspace, observeLeaseWorktree} from "../work_items/task_lease_workspace.ts";
import {authorityStoreSourceAuthority as sourceAuthorityFor, readAuthoritySnapshot} from "../coordination/authority_store.ts";
import {canonicalAuthorityRouteFailure, requireCanonicalAuthority} from "../coordination/local_authority_write.ts";
import {localAuthorityOpenFailure, openRuntimeAuthorityStore as openRuntimeStore,
  requireLocalAuthorityRuntimeRoot as runtimeRoot,
  type LocalAuthorityProviderDependencies} from "../coordination/local_authority_provider.ts";
import {goalRolloutEventLogPath} from "../rollout_receipt_log.ts";
import {isReceiptLogStat, receiptLogStatsEqual, statReceiptLog, type ReceiptLogStat} from "../runtime/receipt_log_snapshot.ts";
import type {RolloutLogReadWitness} from "./resume_condition.ts";

const includesArchivedRows = (query: JsonObject): boolean =>
  query.read_scope === "completed_history" || query.include_archived === true;
const canonicalSourceRows = new Set<string>([...SUMMARY_SOURCES, ...PLANNING_SOURCES, ...RESUME_SOURCES]);

export async function readCanonicalTodoProjection(input: JsonObject, dependencies: LocalAuthorityProviderDependencies = {}): Promise<JsonObject> {
  const source = requireJsonObject(input.source, "canonical Todo read source");
  const contract = input.canonical_contract === undefined ? null
    : requireJsonObject(input.canonical_contract, "canonical Todo contract");
  if (input.canonical_contract_fields !== undefined || (contract && (
    input.kind !== "canonical_fields" || input.query != null || input.read_pipeline !== undefined ||
    input.return_projection === true || source.include_leases === true || source.projection_readback != null ||
    source.goal_ref != null || typeof contract.summary !== "boolean"
  ))) throw new EffectRuntimeRequestError("Todo diagnostics require a read-only canonical summary");
  const observeHolds = input.kind === "query" && input.include_execution_holds === true;
  const canonical = await collectCanonicalTodoSource(observeHolds ? {...source, include_leases: true} : source, dependencies);
  if (canonical.status !== "loaded") return {schema_version: TODO_READ_RESULT, canonical};
  let canonicalResult = canonical;
  if (contract) {
    // Inspect the full checked population before archive, role or display filtering.
    // Only staged successor lookup needs row identities outside this transaction.
    const {todos, todo_ids: _ids, ...metadata} = canonical;
    const rows = originalRecords(todos);
    const diagnostics = evaluateTodoContractDiagnostics(rows, contract.registered_agents);
    canonicalResult = {...metadata, todo_contract_diagnostics: {...diagnostics, population: rows.length},
      todo_contract_rows: contract.summary ? rows.filter(row => row.replan_obligation_id != null).map(
        ({todo_id, role, status, archive_state, resume_when, replan_obligation_id, claimed_by}) =>
          ({todo_id, role, status, archive_state, resume_when, replan_obligation_id, claimed_by})) : []};
    if (!contract.summary) return {schema_version: TODO_READ_RESULT, canonical: canonicalResult};
  }
  const todos = canonical.todos;
  const guards = canonical.goal_acceptance_work_guards ?? {};

  const query = requireJsonObject(input.query ?? {}, "Todo query");
  const includeArchived = includesArchivedRows(query);
  const retained = query.read_scope === "completed_history";
  const expectedLogPath = (typeof source.runtime_root === "string" && typeof source.goal_id === "string")
    ? goalRolloutEventLogPath(source.runtime_root, source.goal_id)
    : null;
  const preProjectionStat = expectedLogPath !== null ? await statReceiptLog(expectedLogPath) : undefined;
  const rolloutReads: RolloutLogReadWitness[] = [];
  let projected = await projectCanonicalTodoFields({...input, todos, retained, include_archived: includeArchived,
    goal_acceptance_contract: canonical.goal_acceptance_contract ?? null,
    goal_acceptance_work_guards: guards},
    {onRolloutLogRead: witness => rolloutReads.push(witness)});
  if (input.read_pipeline !== undefined) {
    if (input.kind !== "canonical_fields" || input.query != null || !Array.isArray(input.read_pipeline) || !input.read_pipeline.length) {
      throw new EffectRuntimeRequestError("Todo select pipeline requires a complete canonical read");
    }
    for (const value of input.read_pipeline) {
      if (projected.rejection) return {...projected, canonical};
      const stage = requireJsonObject(value, "Todo select pipeline stage");
      validateCanonicalSource(canonical, requireJsonObject(stage.expected_source, "Todo select source identity"));
      const selector = requireJsonObject(stage.selector, "Todo native selector");
      const references = requireJsonObject(stage.sources, "Todo select source references");
      if (!Array.isArray(selector.roles) || Object.keys(references).length !== selector.roles.length) {
        throw new EffectRuntimeRequestError("Todo select pipeline must bind every consumed role");
      }
      const fields: JsonObject = {};
      for (const role of selector.roles) {
        const key = `${String(role)}_todos`;
        fields[key] = resolveCanonicalSource(requireJsonObject(projected.fields, "Todo select fields"),
          requireJsonObject(references[key], "Todo select source"), key);
      }
      const selected = await selectTodoReadFields({...selector, fields,
        field_evaluations: projected.field_evaluations, include_source_evaluations: true});
      if (selected.rejection) return {...selected, canonical};
      projected = {...selected, fields: requireJsonObject(selected.projection, "native Todo selection").summaries};
    }
  }
  if (input.query == null || projected.rejection) {
    let replay = {};
    if (contract) {
      const {canonical_contract: _contract, read_observed_at: _readObserved, ...replayRead} = input;
      replay = {replay_read: replayRead};
    }
    let rolloutLogStat: ReceiptLogStat | undefined;
    if (projected.fields && !projected.rejection && expectedLogPath !== null) {
      const postProjectionStat = await statReceiptLog(expectedLogPath);
      if (rolloutReads.length > 0) {
        if (rolloutReads.every(witness =>
          witness.stable && witness.logPath === expectedLogPath &&
          receiptLogStatsEqual(witness.stat, postProjectionStat)
        )) {
          rolloutLogStat = rolloutReads[0]!.stat;
        }
      } else if (preProjectionStat !== undefined && receiptLogStatsEqual(preProjectionStat, postProjectionStat)) {
        rolloutLogStat = preProjectionStat;
      }
    }
    const digests = projected.fields && !projected.rejection
      ? Object.fromEntries(Object.entries(requireJsonObject(projected.fields, "Todo fields"))
          .map(([key, field]) => [key, canonicalAuthoritySha256(field)]))
      : null;
    // A receipt append or a new store revision is an invalidation hint. Reuse
    // requires the same complete inputs, including lifetime, guards and both
    // roles. Holds are always projected from the current lease snapshot.
    const {provider_revision, cursor, leases, ...facts} = canonical;
    const log = input.rollout_event_source as JsonObject | undefined;
    const quotaBasis = digests && rolloutLogStat && input.kind === "canonical_fields" &&
        !input.read_pipeline && !source.projection_readback &&
        log?.runtime_root === source.runtime_root && log?.goal_id === source.goal_id
      ? canonicalAuthoritySha256([source.goal_id, facts, digests]) : null;
    return {
      ...(input.return_projection === true && projected.projection
        ? {schema_version: TODO_READ_RESULT, projection: projected.projection, field_evaluations: projected.field_evaluations}
        : {...projected, canonical: canonicalResult}),
      ...(rolloutLogStat !== undefined ? {rollout_log_stat: rolloutLogStat} : {}),
      ...(digests ? {source_projection: {source_row_fields: [...canonicalSourceRows],
        source: Object.fromEntries(["source_authority", "store_identity", "provider_revision", "cursor"].map(key => [key, canonical[key]])),
        ...replay, field_digests: digests, quota_basis: quotaBasis}} : {})};
  }
  const result = await todoListPayload(input, originalRecords(canonical.todos), projected, canonical);
  if (!result.payload || (!observeHolds && input.continuation === undefined)) return result;
  const offered = originalRecords(requireJsonObject(result.payload, "Todo list").todos);
  const agent = requireNonEmptyString(query.agent_id, "agent_id");
  const at = new Date(requireNonEmptyString(input.read_observed_at, "read_observed_at"));
  const holds = observeHolds ? {execution_holds: executionHolds({...canonical, goal_id: source.goal_id}, offered, agent, at)} : {};
  if (input.continuation === undefined) return {...result, ...holds};
  const scope = requireJsonObject(input.continuation, "continuation");
  return {...result, ...holds, payload: continuationInventory(offered, agent, scope)};
}

function changedSource(): never {
  throw new EffectRuntimeRequestError("quota canonical source changed; restart the complete guarded read", "quota_canonical_source_changed");
}

function matchesSource(canonical: JsonObject, expected: JsonObject): boolean {
  if (canonical.status !== "loaded" || Object.keys(expected).length !== 4 ||
      expected.source_authority !== canonical.source_authority || expected.store_identity !== canonical.store_identity ||
      typeof expected.provider_revision !== "string" || typeof expected.cursor !== "string") changedSource();
  return expected.provider_revision === canonical.provider_revision && expected.cursor === canonical.cursor;
}

function validateCanonicalSource(canonical: JsonObject, expected: JsonObject): void {
  if (!matchesSource(canonical, expected)) changedSource();
}

/** Both transport forms re-read the original provider and Goal log. The
 * revision is a fast equality test, never a substitute for changed facts. */
function quotaSource(witness: JsonObject) {
  const read = requireJsonObject(witness.read, "quota source read");
  if (read.kind !== "canonical_fields" || read.query != null || read.canonical_contract !== undefined || read.canonical_contract_fields !== undefined) {
    throw new EffectRuntimeRequestError("quota source requires the original complete canonical read");
  }
  const source = requireJsonObject(read.source, "quota source");
  const expected = requireJsonObject(witness.expected_source, "quota source identity");
  const key = JSON.stringify(canonicalAuthorityJson({read, expected,
    quota_basis: witness.quota_basis ?? null, rollout_log_stat: witness.rollout_log_stat ?? null}));

  async function refresh(dependencies: LocalAuthorityProviderDependencies, needsLeases: boolean) {
    const projected = await readCanonicalTodoProjection(
      needsLeases ? {...read, source: {...source, include_leases: true}} : read, dependencies);
    const canonical = requireJsonObject(projected.canonical, "quota canonical source");
    const {leases, ...metadata} = canonical;
    if (canonical.status !== "loaded" || projected.rejection) {
      return {ok: false as const, error: {...projected, canonical: metadata, schema_version: TODO_READ_RESULT}};
    }
    const sameHead = matchesSource(canonical, expected);
    if (!sameHead || (isReceiptLogStat(witness.rollout_log_stat) &&
        (!isReceiptLogStat(projected.rollout_log_stat) ||
        !receiptLogStatsEqual(witness.rollout_log_stat, projected.rollout_log_stat)))) {
      if (typeof witness.quota_basis !== "string" || !isReceiptLogStat(witness.rollout_log_stat) ||
          !isReceiptLogStat(projected.rollout_log_stat) ||
          requireJsonObject(projected.source_projection, "quota projection").quota_basis !== witness.quota_basis) changedSource();
    }
    return {ok: true as const, projected,
      snapshot: {goal_id: source.goal_id, handoff_mode: canonical.handoff_mode, leases}};
  }
  return {key, source, expected, refresh};
}

/** Full-tree transport, with provider facts immutable. Independent additions and
 * the acceptance owner's observation do not acquire provider provenance. */
function resolveCanonicalSource(fields: JsonObject, reference: JsonObject, expectedField?: string, fieldDigests?: JsonObject): JsonObject {
  if ((reference.field !== "agent_todos" && reference.field !== "user_todos") ||
      expectedField !== undefined && reference.field !== expectedField) {
    throw new EffectRuntimeRequestError("quota source field must name the consumed Todo role");
  }
  const field = requireJsonObject(fields[reference.field], "quota source field");
  if ((fieldDigests?.[reference.field] ?? canonicalAuthoritySha256(field)) !== reference.field_sha256) {
    throw new EffectRuntimeRequestError("quota source projection no longer matches the original complete read", "quota_canonical_source_changed");
  }
  const record = JSON.parse(JSON.stringify(field)) as JsonObject;
  if (!Array.isArray(reference.changes)) throw new EffectRuntimeRequestError("quota source changes must be an array");
  for (const raw of reference.changes) {
    const change = requireJsonObject(raw, "quota source change");
    if (!Array.isArray(change.path) || !change.path.length ||
        change.path.some(key => typeof key !== "string" && !(typeof key === "number" && Number.isSafeInteger(key) && key >= 0)) ||
        (change.delete === true) === Object.hasOwn(change, "value")) {
      throw new EffectRuntimeRequestError("invalid complete-source change");
    }
    const path = change.path as (string | number)[];
    let parent: any = record;
    for (const key of path.slice(0, -1)) {
      if (parent === null || typeof parent !== "object" || !Object.hasOwn(parent, key)) {
        throw new EffectRuntimeRequestError("quota source change path is absent");
      }
      parent = parent[key];
    }
    const last = path.at(-1)!;
    if (parent === null || typeof parent !== "object" || Array.isArray(parent) &&
        (typeof last !== "number" || last >= parent.length || change.delete === true)) {
      throw new EffectRuntimeRequestError("quota source change parent is invalid");
    }
    if (change.delete === true) {
      if (!Object.hasOwn(parent, last)) throw new EffectRuntimeRequestError("quota source deletion is absent");
      delete parent[last];
    } else Object.defineProperty(parent, last, {value: change.value, enumerable: true, writable: true, configurable: true});
  }
  // JSON cloning owns containers while retaining primitive values. Exact
  // equality already proves an unchanged primitive; containers and altered
  // scalar values retain their full canonical digest comparison.
  for (const [key, value] of Object.entries(field)) {
    const unchangedScalar = value === record[key] && (value === null || typeof value !== "object");
    if (key !== "goal_acceptance_contract" && (!Object.hasOwn(record, key) ||
        !unchangedScalar && canonicalAuthoritySha256(value) !== canonicalAuthoritySha256(record[key]))) {
      throw new EffectRuntimeRequestError("canonical Todo facts cannot be replaced by caller source differences");
    }
  }
  if ([...canonicalSourceRows].some(key => Object.hasOwn(record, key) && !Object.hasOwn(field, key))) {
    throw new EffectRuntimeRequestError("canonical Todo facts cannot be added in caller source lanes");
  }
  if (!Array.isArray(reference.python_values ?? []) || (reference.python_values as unknown[][] | undefined)?.some(fact =>
      !Array.isArray(fact) || !Array.isArray(fact[0]) || !fact[0].length ||
      Object.hasOwn(field, fact[0][0]) && fact[0][0] !== "goal_acceptance_contract")) {
    throw new EffectRuntimeRequestError("canonical Todo scalar facts cannot be replaced by caller source differences");
  }
  return decodeTodoReadSource({record, python_values: reference.python_values ?? []});
}

const EXPECTED_WITNESS_FIELDS = ["source_authority", "provider_revision", "cursor"] as const;

async function loadCanonicalAuthorityHeadWitness(
  rawRuntimeRoot: unknown,
  rawGoalId: unknown,
  dependencies: LocalAuthorityProviderDependencies = {},
): Promise<{ok: true; goalId: string; head: JsonObject; snapshot: JsonObject} | {ok: false; canonical: JsonObject}> {
  let sourceAuthority = "file_v0";
  try {
    const root = runtimeRoot(rawRuntimeRoot);
    const goalId = requireAuthorityStoreId(rawGoalId, "goal id");
    await requireCanonicalAuthority(root, goalId, "todo_read");
    const store = await openRuntimeStore(root, goalId, dependencies);
    sourceAuthority = sourceAuthorityFor(store);
    const {identity, authority} = await readAuthoritySnapshot(store);
    if (identity.status !== "available") {
      return {ok: false, canonical: {
        ...identity, schema_version: LOCAL_COORDINATION_TODO_LIST_RESULT_SCHEMA,
        source_authority: sourceAuthority, decision_read_from_provider: true, legacy_fallback_used: false}};
    }
    if (authority.status !== "loaded") {
      return {ok: false, canonical: {
        ...authority, schema_version: LOCAL_COORDINATION_TODO_LIST_RESULT_SCHEMA,
        source_authority: sourceAuthority, decision_read_from_provider: true, legacy_fallback_used: false}};
    }
    return {
      ok: true,
      goalId,
      snapshot: authority.head,
      head: {
        status: "loaded",
        source_authority: sourceAuthority,
        store_identity: identity.store_identity,
        provider_revision: authority.provider_revision,
        cursor: authority.cursor,
      },
    };
  } catch (error) {
    if (error instanceof EffectRuntimeRequestError) throw error;
    return {ok: false, canonical: {
      schema_version: LOCAL_COORDINATION_TODO_LIST_RESULT_SCHEMA,
      status: "failed",
      reason_code: "canonical_snapshot_unavailable",
      reason: error instanceof Error ? error.message : "invalid authority check",
      source_authority: sourceAuthority,
      decision_read_from_provider: true,
      legacy_fallback_used: false,
      ...localAuthorityOpenFailure(error),
      ...canonicalAuthorityRouteFailure(error)}};
  }
}

/** Verify whether the live canonical Todo head revision and cursor match a previously captured witness. */
export async function verifyCanonicalTodoAuthorityWitness(
  value: unknown,
  dependencies: LocalAuthorityProviderDependencies = {},
): Promise<JsonObject> {
  const input = requireJsonObject(value, "Todo authority witness verification");
  if (input.schema_version !== "todo_authority_head_verify_v0") {
    throw new EffectRuntimeRequestError("Todo authority witness schema mismatch");
  }
  const rawExpected = input.expected_witness;
  if (typeof rawExpected !== "object" || rawExpected === null || Array.isArray(rawExpected)) {
    return {schema_version: "todo_authority_head_verify_result_v0", fresh: false, reason_code: "expected_witness_incomplete"};
  }
  const expected = rawExpected as JsonObject;
  if (!EXPECTED_WITNESS_FIELDS.every(key => typeof expected[key] === "string" && (expected[key] as string).trim() !== "")) {
    return {schema_version: "todo_authority_head_verify_result_v0", fresh: false, reason_code: "expected_witness_incomplete"};
  }
  try {
    const live = await loadCanonicalAuthorityHeadWitness(input.runtime_root, input.goal_id, dependencies);
    if (!live.ok) {
      return {schema_version: "todo_authority_head_verify_result_v0", fresh: false, reason_code: String(live.canonical.reason_code ?? "canonical_head_unavailable")};
    }
    const matches = EXPECTED_WITNESS_FIELDS.every(key => live.head[key] === expected[key]) &&
      (expected.store_identity === undefined || live.head.store_identity === expected.store_identity);
    return {
      schema_version: "todo_authority_head_verify_result_v0",
      fresh: matches,
      reason_code: matches ? "matched" : "canonical_witness_drifted",
      source_authority: live.head.source_authority,
      provider_revision: live.head.provider_revision,
      cursor: live.head.cursor,
    };
  } catch {
    return {schema_version: "todo_authority_head_verify_result_v0", fresh: false, reason_code: "canonical_witness_check_failed"};
  }
}

/** Batch quota planning from already-loaded canonical summaries after checking
 * the live authority head and rollout log stat against mutation/unavailability. */
export async function projectCanonicalQuotaBatch(
  value: unknown,
  dependencies: LocalAuthorityProviderDependencies = {},
): Promise<JsonObject> {
  const input = requireJsonObject(value, "quota planning batch");
  if (input.schema_version !== "todo_quota_planning_batch_v0") {
    throw new EffectRuntimeRequestError("quota planning batch schema mismatch");
  }
  if (!Array.isArray(input.requests) || !input.requests.length || input.requests.length > 2) {
    throw new EffectRuntimeRequestError("quota planning batch requires one or two requests");
  }
  if (!Array.isArray(input.authority_checks) || !input.authority_checks.length || input.authority_checks.length > 2) {
    throw new EffectRuntimeRequestError("quota planning batch requires explicit authority checks");
  }
  const needsLeases = input.requests.some(observesExecutionHolds);
  if (needsLeases && input.requests.length !== input.authority_checks.length) {
    throw new EffectRuntimeRequestError("each quota request must have its own authority check");
  }
  // Retain only this request's checked heads. The user and agent summaries
  // commonly share one provider revision and one receipt-log witness.
  const verified = new Map<string, JsonObject>();
  const snapshots: JsonObject[] = [];
  for (const rawCheck of input.authority_checks) {
    const check = requireJsonObject(rawCheck, "quota authority check");
    const {key, source, expected, refresh} = quotaSource(check);
    const prior = verified.get(key);
    if (prior) {
      snapshots.push(prior);
      continue;
    }
    const live = await loadCanonicalAuthorityHeadWitness(source.runtime_root, source.goal_id, dependencies);
    if (!live.ok) return {schema_version: TODO_READ_RESULT, canonical: live.canonical};
    const sameRevision = matchesSource(live.head, expected);
    if (!isReceiptLogStat(check.rollout_log_stat)) changedSource();
    const currentStat = await statReceiptLog(goalRolloutEventLogPath(String(source.runtime_root), live.goalId));
    let snapshot = live.snapshot;
    if (!sameRevision || !receiptLogStatsEqual(currentStat, check.rollout_log_stat)) {
      const current = await refresh(dependencies, needsLeases);
      if (!current.ok) return current.error;
      snapshot = current.snapshot;
    } else if (needsLeases && snapshot.handoff_mode === "hard_lease") {
      indexCoordinationProjection(snapshot, live.goalId);
    }
    verified.set(key, snapshot);
    snapshots.push(snapshot);
  }
  const wires = input.requests.map((value, index) => {
    const request = requireJsonObject(value, "quota planning request");
    if (!observesExecutionHolds(request)) return projectTodoQuotaPlanning(request);
    const head = snapshots[index];
    if (!head) throw new EffectRuntimeRequestError("quota selection requires its checked source");
    return projectTodoQuotaPlanning(request, head);
  });
  return {schema_version: "todo_quota_planning_batch_result_v0", quota_wires: wires};
}

function observesExecutionHolds(request: unknown): boolean {
  const input = requireJsonObject(request, "quota request");
  return input.summary_request != null &&
    requireJsonObject(input.summary_request, "quota summary").include_execution_holds === true;
}

/** Resolve complete source differences against one freshly validated provider
 * revision. Nothing is retained between RPCs; supplied evidence remains supplied. */
export async function readCanonicalQuotaProjection(input: JsonObject, dependencies: LocalAuthorityProviderDependencies = {}): Promise<JsonObject> {
  if (!Array.isArray(input.requests) || !input.requests.length || input.requests.length > 2) {
    throw new EffectRuntimeRequestError("quota projection requires one or two explicit source requests");
  }
  const reads = new Map<string, {projected: JsonObject; snapshot: JsonObject}>();
  const wires: JsonObject[] = [];
  const needsLeases = input.requests.some(observesExecutionHolds);
  for (const value of input.requests) {
    let request = requireJsonObject(value, "quota projection request");
    let snapshot: JsonObject | undefined;
    const summary = requireJsonObject(request.summary_request, "quota summary request");
    if (summary.source_reference !== undefined) {
      const reference = requireJsonObject(summary.source_reference, "quota source reference");
      const {key, refresh} = quotaSource(reference);
      let current = reads.get(key);
      if (!current) {
        const fresh = await refresh(dependencies, needsLeases);
        if (!fresh.ok) return fresh.error;
        current = fresh;
        reads.set(key, current);
      }
      const {projected} = current;
      if (observesExecutionHolds(request)) snapshot = current.snapshot;
      // These digests were produced with these fields by the fresh read above;
      // no caller-supplied digest or field survives between requests.
      const fieldDigests = requireJsonObject(requireJsonObject(projected.source_projection,
        "quota source projection").field_digests, "quota source field digests");
      const source = {record: resolveCanonicalSource(requireJsonObject(projected.fields, "quota source fields"), reference, undefined, fieldDigests),
        python_values: reference.python_values ?? []};
      request = {...request, summary_request: {...summary, source}};
    }
    if (observesExecutionHolds(request) && !snapshot) {
      throw new EffectRuntimeRequestError("quota execution holds require a canonical reference");
    }
    wires.push(projectTodoQuotaPlanning(request, snapshot));
  }
  return {schema_version: TODO_READ_RESULT, quota_wires: wires};
}

async function collectCanonicalTodoSource(source: JsonObject, dependencies: LocalAuthorityProviderDependencies = {}): Promise<JsonObject> {
  const todos: unknown[] = [], leases: unknown[] = [], guards: JsonObject = {};
  let after: unknown = null, first: JsonObject | null = null;
  do {
    const page = await readCanonicalSnapshotInProcess({schema_version: LOCAL_COORDINATION_TODO_SNAPSHOT_PAGE_REQUEST_SCHEMA,
      runtime_root: source.runtime_root, goal_id: source.goal_id, include_leases: source.include_leases === true,
      projection_readback: source.projection_readback ?? null, after}, dependencies);
    if (page.status !== "page") return {
      ...page, schema_version: LOCAL_COORDINATION_TODO_LIST_RESULT_SCHEMA};
    if (first === null) first = page;
    todos.push(...page.todos as unknown[]);
    if (Array.isArray(page.leases)) leases.push(...page.leases);
    Object.assign(guards, page.goal_acceptance_work_guards ?? {});
    after = page.next;
  } while (after !== null);
  const snapshot = requireJsonObject(first!.snapshot, "canonical snapshot identity");
  return {schema_version: LOCAL_COORDINATION_TODO_LIST_RESULT_SCHEMA,
    status: "loaded", ...requireJsonObject(first!.metadata, "canonical Todo metadata"),
    todos, todo_ids: todos.map(value => requireJsonObject(value, "canonical Todo").todo_id),
    store_identity: snapshot.store_identity,
    ...(source.include_leases === true ? {leases} : {}),
    source_authority: first!.source_authority, provider_revision: snapshot.provider_revision,
    cursor: snapshot.cursor, decision_read_from_provider: true, legacy_fallback_used: false,
    ...(Object.hasOwn(requireJsonObject(first!.metadata, "canonical metadata"), "goal_acceptance_contract") ? {goal_acceptance_work_guards: guards} : {})};
}

const originalRecords = (value: unknown): JsonObject[] => Array.isArray(value) ? value.map(row => requireJsonObject(row, "Todo source row")) : [];

function progressSource(canonical: JsonObject, todo: JsonObject): string {
  return canonicalAuthoritySha256([todo,
    requireJsonObject(canonical.goal_acceptance_work_guards ?? {}, "work guards")[String(todo.todo_id)] ?? null]);
}

/** Read the selected Todo and lease facts at one checked provider revision.
 * Reuse full collection validation; only the fields used by preparation cross
 * the caller boundary. This read acquires no lease and grants no readiness. */
export async function readExecutionPreparationSource(input: JsonObject, dependencies: LocalAuthorityProviderDependencies = {}): Promise<JsonObject> {
  const takeover = input.include_takeover_basis === undefined ? false
    : requireBoolean(input.include_takeover_basis, "include_takeover_basis");
  const source = requireJsonObject(input.source, "execution preparation source");
  const goalId = requireNonEmptyString(source.goal_id, "goal_id");
  const todoId = id(input.todo_id);
  if (!todoId || todoId !== input.todo_id) throw new EffectRuntimeRequestError("execution preparation requires an exact Todo id");
  const canonical = await collectCanonicalTodoSource({
    runtime_root: source.runtime_root, goal_id: goalId, include_leases: true,
  }, dependencies);
  const unavailable = {schema_version: TODO_READ_RESULT, execution_preparation_source: null};
  if (canonical.status !== "loaded") return unavailable;
  const todo = originalRecords(canonical.todos).find(row => row.todo_id === todoId);
  if (!todo) return unavailable;
  const workspace = source.workspace_path;
  const observe = typeof workspace === "string" ? () => observeLeaseWorktree(workspace) : undefined;
  const selected = originalRecords(canonical.leases).filter(row => row.todo_id === todoId);
  const lease = selected.length === 1 ? selected[0]! : null;
  const progress = takeover && typeof input.progress_after_version === "number";
  const digest = takeover ? progressSource(canonical, todo) : null;
  let acquisition = null;
  // A retired lease may have been issued against the entire Goal. Only its own
  // acquisition can identify that fence. Never use it to authorize a new write.
  if (progress && lease && typeof lease.version === "number" && lease.version > Number(input.progress_after_version)) {
    const prior = await readLocalCoordinationTodoSource({
      schema_version: "loopx_local_coordination_todo_source_request_v0",
      runtime_root: source.runtime_root, goal_id: goalId,
      source: {source_authority: canonical.source_authority, store_identity: canonical.store_identity},
    }, dependencies, lease);
    const original = originalRecords(prior.todos).find(row => row.todo_id === todoId);
    if (prior.status === "loaded" && original && progressSource(prior, original) === digest) {
      acquisition = canonicalAuthoritySha256(prior.goal_acceptance_contract ?? null);
    }
  }
  const leases = await Promise.all(selected.map(async ({todo_id, schema_version, status, owner, acquired_at, updated_at, expires_at,
      idempotency_key, version, lease_epoch, write_repository, write_workspace, bound_turn_instance_id}) =>
      ({todo_id, schema_version, status, owner, expires_at, idempotency_key, version, lease_epoch,
        ...(bound_turn_instance_id !== undefined ? {bound_turn_instance_id} : {}),
        ...(takeover ? {acquired_at, updated_at, write_repository} : {}),
        ...(status === "active" && write_workspace != null && observe !== undefined
          ? {workspace_matches: await matchesObservedLeaseWorkspace(write_workspace, observe)} : {})})));
  return {schema_version: TODO_READ_RESULT, execution_preparation_source: {
    goal_id: goalId, todo_id: todoId, handoff_mode: canonical.handoff_mode,
    source_authority: canonical.source_authority, provider_revision: canonical.provider_revision,
    decision_read_from_provider: canonical.decision_read_from_provider,
    legacy_fallback_used: canonical.legacy_fallback_used,
    todo: {todo_id: todoId, status: todo.status, claimed_by: todo.claimed_by}, leases,
    ...(takeover ? {
      // A recovery lease spans attempts. Only the exact task and its bound checks
      // identify that work. Keep the complete acceptance fence for each write.
      progress_source_sha256: digest,
      ...(progress ? {lease, lease_active: leaseIsActive(lease, new Date()), acquisition} : {}),
      takeover_basis: {todo, acceptance_sha256: canonicalAuthoritySha256(canonical.goal_acceptance_contract ?? null)},
    } : {}),
  }};
}

export async function readHistoricalTodoProjection(input: JsonObject): Promise<JsonObject> {
  const source = requireJsonObject(input.source, "historical Todo read source");
  const canonical = await readLocalCoordinationTodoSource({schema_version: "loopx_local_coordination_todo_source_request_v0",
    runtime_root: source.runtime_root, goal_id: source.goal_id, source: source.original_source});
  if (canonical.status !== "loaded") return {schema_version: TODO_READ_RESULT, canonical};
  return {...await projectCanonicalTodoFields({...input, todos: canonical.todos,
    goal_acceptance_contract: canonical.goal_acceptance_contract ?? null,
    goal_acceptance_work_guards: canonical.goal_acceptance_work_guards ?? null}), canonical};
}

async function todoListPayload(input: JsonObject, original: JsonObject[], fields: JsonObject, canonical: JsonObject): Promise<JsonObject> {
  const query = requireJsonObject(input.query, "Todo list query");
  const includeArchived = includesArchivedRows(query);
  const fullText = query.full_text === undefined ? false : requireBoolean(query.full_text, "full_text");
  const summary = query.summary === undefined ? false : requireBoolean(query.summary, "Todo summary view");
  if (fullText && (query.thin === true || query.json_references === true || summary))
    throw new EffectRuntimeRequestError("Full Todo body reads cannot use compact presentation");
  if (summary && (query.thin || query.todo_id)) throw new EffectRuntimeRequestError("Todo summary cannot be combined with thin or exact reads");
  const sourceName = requireNonEmptyString(canonical.source_authority, "canonical Todo source authority");
  const roles: unknown[] = query.role == null ? ["user", "agent"] : [query.role];
  const select = async (source: JsonObject) => selectTodoReadFields({...input, fields: source.fields,
    field_evaluations: source.field_evaluations, roles, status: query.status ?? null,
    // Summaries apply their own cap. Exact reads must retain all fields and
    // detect ambiguity before any list limit can hide another matching row.
    todo_id: query.todo_id ?? null, agent_id: query.agent_id ?? null,
    limit: summary || query.todo_id ? null : query.limit ?? null, source_name: sourceName});
  let selected = await select(fields);
  if (selected.rejection) return selected;
  let projection = requireJsonObject(selected.projection, "Todo read projection");
  if (query.read_scope !== "completed_history" && query.todo_id && !(projection.todos as unknown[]).length) {
    const archived = canonicalTodoReadItems(original).filter(row => row.archive_state === "archive");
    const target = archived.find(row => row.todo_id === query.todo_id);
    if (target && roles.includes(target.role)) {
      const section = target.source_section || "Completed Work Archive";
      const item = structureCanonicalTodo(target, target.role, section);
      const grouped = await projectTodoReadGroup({...input, items: [item], role: item.role, source_section: section,
        lineage: archived, resume_lineage: archived.map(row => structureCanonicalTodo(row, row.role ?? null, row.source_section ?? section)),
        evaluated: false, item_limit: null, full_selection: true});
      if (grouped.rejection) return grouped;
      const key = `${String(target.role)}_todos`, exact = {fields: {[key]: grouped.summary}, field_evaluations: {[key]: grouped.visible_evaluations}};
      selected = await select(exact);
      if (selected.rejection) return selected;
      projection = requireJsonObject(selected.projection, "archived Todo projection");
    }
  }
  let todos = projection.todos as JsonObject[];
  if (input.continuation !== undefined) {
    if (query.role !== "agent" || query.status != null || query.todo_id != null || query.limit != null ||
        query.thin || summary || query.json_references || includeArchived || fullText) {
      throw new EffectRuntimeRequestError("Continuation requires a complete agent Todo read");
    }
    return {schema_version: TODO_READ_RESULT, payload: {todos}};
  }
  // Restore only already-selected bodies. Scope, status, archive and limits
  // remain the existing owner's decisions; all bodies share this source head.
  if (fullText) {
    const identity = (row: JsonObject) => JSON.stringify([row.todo_id, row.role, row.archive_state ?? "active"]);
    const bodies = new Map<string, JsonObject | null>();
    for (const row of original) {
      const key = identity(row);
      bodies.set(key, bodies.has(key) ? null : row);
    }
    for (const item of todos) {
      const source = bodies.get(identity(item));
      if (!source) throw new Error("Todo detail cannot recover an unambiguous full source body");
      item.text = String(source.text ?? "");
      if (Object.hasOwn(source, "supervise_recommendation") && !Object.hasOwn(item, "supervise_recommendation")) {
        // read_codec strips malformed supervise_recommendation to avoid leaking raw payloads;
        // preserve a boolean invalid marker on full_text reads so consumers fail closed.
        try {
          normalizeTodoSuperviseRecommendation(source.supervise_recommendation);
        } catch {
          item.supervise_recommendation_invalid = true;
        }
      }
    }
  } else if (query.todo_id && todos.length === 1) {
    const item = todos[0]!;
    const matching = original.filter(row => row.todo_id === query.todo_id && row.role === item.role &&
      (row.archive_state ?? "active") === (item.archive_state ?? "active"));
    if (matching.length !== 1) throw new Error("Todo detail cannot recover an unambiguous full source body");
    item.text = String(matching[0]!.text ?? "");
  }
  const matchedCount = todos.length;
  const hot = !fullText && !includeArchived && query.agent_id && query.limit == null &&
    query.role == null && query.status == null && query.todo_id == null;
  if (hot && !summary) {
    const summaries = requireJsonObject(projection.summaries, "Todo summaries");
    for (const [key, summary] of Object.entries(summaries)) summaries[key] = compactTodoReadSummary(
      requireJsonObject(summary, "Todo summary"), key.replace(/_todos$/, ""), null);
    todos = Object.values(summaries).flatMap(value => requireJsonObject(value, "Todo summary").items as JsonObject[]);
  }
  const payload: JsonObject = {ok: true, dry_run: true, read_only: true, command: "list", goal_id: query.goal_id,
    role: query.role ?? "all", status_filter: query.status ?? null, source: sourceName, todo_count: matchedCount,
    todos, ...(fullText ? {full_text: true} : {}), ...(query.include_archived === true ? {include_archived: true} : {}),
    state_file: query.state_file, project: query.project ?? null,
    authority_read: {source_authority: canonical.source_authority, provider_revision: canonical.provider_revision,
      cursor: canonical.cursor, todo_read_model: canonical.todo_read_model,
      decision_read_from_provider: true, legacy_fallback_used: false}};
  if (query.agent_id) Object.assign(payload, {agent_id_filter: query.agent_id, unfiltered_todo_count: projection.unfiltered_count,
    filter_semantics: "agent todos include unclaimed items plus claimed_by=<agent>; " +
      "User gates use global_gate, then blocks_agent, then legacy claimed_by scope; " +
      "User actions use bound_agent, then legacy claimed_by scope; unscoped items remain visible"});
  if (hot) Object.assign(payload, {returned_todo_count: todos.length,
    todo_list_projection: todoReadProjectionContract(matchedCount, todos.length, null)});
  if (query.limit != null) Object.assign(payload, {explicit_limit: query.limit,
    unfiltered_todo_count: projection.unfiltered_count, returned_todo_count: todos.length,
    todo_list_projection: todoReadProjectionContract(Number(projection.uncapped_todo_count), todos.length, Number(query.limit))});
  if (query.todo_id) {
    const item = todos[0], relations: JsonObject = {};
    const relationFields = ["claimed_by", "bound_agent", "goal_bound", "blocks_agent", "excluded_agents", "global_gate", "unblocks_todo_id",
      "successor_todo_ids", "completion_continuation", "completion_recovery", "superseded_by", "resume_when", "resume_monitor_generation",
      "resume_condition", "resume_ready", "decision_scope", "required_decision_scopes", "required_write_scopes", "required_capabilities",
      "target_capabilities", "task_class", "action_kind", "continuation_policy", "target_key", "cadence", "next_due_at", "expires_at"];
    if (item) for (const key of relationFields) if (item[key] != null && (!Array.isArray(item[key]) || (item[key] as unknown[]).length)) relations[key] = item[key];
    Object.assign(payload, {todo_id_filter: query.todo_id, matched: todos.length > 0, relations,
      ...(todos.length > 1 ? {ambiguous: true} : {}), ...(todos.length === 0 ? {not_found: true} : {})});
  }
  Object.assign(payload, projection.summaries);
  // The existing formatter is composed here, so a public read never calls back
  // across runtimes for fields of the result it just received.
  const result = summary ? compactTodoQueueSummary(payload, Boolean(hot)) :
    query.todo_id ? projectTodoContextPage({detail_payload: payload}) : query.thin ? compactThinTodoRead(payload) :
    query.json_references ? projectTodoContextPage({list_payload: payload}) : payload;
  const shownCount = query.todo_id ? Number(result.todo !== null) : (result.todos as JsonObject[]).length;
  const observed = String(input.read_observed_at);
  result.projection_envelope = sealProjectionEnvelope({schema_version: PROJECTION_ENVELOPE_SEAL_REQUEST,
    projection: "goal_todo_read", observed_at: observed,
    sources: [{source_id: sourceName, read_status: "read", last_read_at: observed,
      item_count: original.length}],
    coverage: {scope: "goal_todo_query", expected_count: projection.uncapped_todo_count,
      included_count: projection.uncapped_todo_count, shown_count: shownCount,
      available_count: projection.uncapped_todo_count, omitted: []}});
  const includeAcceptance = includeTodoAcceptance(input, query);
  const completeSource = includeAcceptance && !query.role && !query.status && !query.todo_id && !query.agent_id && query.limit == null &&
    !query.thin && !query.json_references && !summary && !fullText && !includeArchived;
  const sourceFields = requireJsonObject(fields.fields, "canonical Todo fields");
  const sourceIdentity = Object.fromEntries(["source_authority", "store_identity", "provider_revision", "cursor"].map(key => [key, canonical[key]]));
  const {query: _query, read_observed_at: _readObserved, ...producer} = input;
  return {schema_version: TODO_READ_RESULT, payload: result,
    ...(completeSource ? {source_projection: {source: sourceIdentity, source_row_fields: [...canonicalSourceRows],
      field_digests: Object.fromEntries(["user_todos", "agent_todos"].map(key => [key, canonicalAuthoritySha256(result[key])])),
      replay_read: {...producer, kind: "canonical_fields", read_pipeline: [{expected_source: sourceIdentity,
        sources: Object.fromEntries(["user_todos", "agent_todos"].map(field => [field,
          {field, field_sha256: canonicalAuthoritySha256(sourceFields[field]), changes: [], python_values: []}])),
        selector: {roles, status: null, todo_id: null, agent_id: null, limit: null, source_name: sourceName,
          observed_at: input.observed_at, evaluated_at: input.evaluated_at}}]}}} : {}),
    ...(includeAcceptance && canonical.goal_acceptance_oracle_observation_basis ? {canonical_acceptance: {
      goal_acceptance_contract: canonical.goal_acceptance_contract,
      goal_acceptance_oracle_observation_basis: canonical.goal_acceptance_oracle_observation_basis,
    }} : {})};
}

export async function readCompletionEvidence(input: JsonObject): Promise<JsonObject> {
  let facts = input;
  if (input.source != null) {
    const canonical = await collectCanonicalTodoSource(requireJsonObject(input.source, "completion evidence source"));
    if (canonical.status !== "loaded") return {schema_version: TODO_READ_RESULT, canonical};
    const records = originalRecords(canonical.todos), expected = id(input.expected_todo_id) ?? input.expected_todo_id;
    const todo = records.find(row => id(row.todo_id) === expected);
    if (!todo) return {schema_version: TODO_READ_RESULT, completion_error:
      `durable completion todo_id '${String(expected)}' was not found in canonical provider state`};
    facts = {...input, todo, existing_todo_ids: records.map(row => id(row.todo_id)).filter(Boolean)};
  }
  return {schema_version: TODO_READ_RESULT, completion: projectCompletionEvidence(facts)};
}
