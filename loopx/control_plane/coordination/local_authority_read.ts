import {configuredGoalChecks, hasGoalAcceptanceBasis} from "../goals/acceptance_contract.ts";
/** Canonical Todo reads and projection confirmation share one provider snapshot. */
import type {JsonObject} from "../effect_program.ts";
import {requireJsonObject} from "../runtime_decode.ts";
import {acceptanceWorkGuard, GoalAcceptanceRead} from "../goals/acceptance_contract.ts";
import {authorityStoreSourceAuthority as sourceAuthorityFor,
  type AuthorityStoreCommittedTransaction} from "./authority_store.ts";
import {authorityUnicodeCompare, canonicalAuthoritySha256, hasExactAuthorityKeys, parseAuthorityCursor,
  requireAuthorityStoreId} from "./authority_store_codec.ts";
import {openRuntimeAuthorityStore as openRuntimeStore, requireLocalAuthorityRuntimeRoot as runtimeRoot,
  localAuthorityOpenFailure, type LocalAuthorityProviderDependencies} from "./local_authority_provider.ts";
import {CoordinationProjectionRead, indexCoordinationProjectionTodos, validateCoordinationTodoReadModel} from "./coordination_projection.ts";
import {COORDINATION_STATE_CONTRACT, LOCAL_COORDINATION_TODO_LIST_REQUEST_SCHEMA, LOCAL_COORDINATION_TODO_LIST_RESULT_SCHEMA,
  LOCAL_COORDINATION_TODO_READ_REQUEST_SCHEMA, LOCAL_COORDINATION_TODO_READ_RESULT_SCHEMA} from "./coordination_state_contract.generated.ts";
import {decodeProjectionReadback, confirmProjectionReadback} from "../todos/projection_delivery.ts";
import {canonicalAuthorityRouteFailure, requireCanonicalAuthority} from "./local_authority_write.ts";
import {COORDINATION_TODO_CLAIM_RECEIPT_SCHEMA} from "./todo_claim.ts";
import {completionTurnOperationId,
  COORDINATION_TODO_TERMINAL_LIFECYCLE_RECEIPT_SCHEMA} from "./todo_terminal_lifecycle.ts";
import {leaseAcquireOperationId} from "./task_lease_acquire.ts";
import {CANONICAL_TASK_LEASE_TRANSFER_RECEIPT_SCHEMA} from "./task_lease_lifecycle.ts";
import {COORDINATION_TODO_UPDATE_RECEIPT_SCHEMA} from "./todo_update.ts";

/** Shared admission for full and paged collection reads. Pagination changes
 * transport only; retained records, read-model validation and acceptance keep
 * this same owner. */
export function canonicalTodoCollection(head: JsonObject, goalId: string, includeLeases: boolean) {
  const read = new CoordinationProjectionRead(head, goalId);
  const acceptanceRead = new GoalAcceptanceRead(head, goalId, read);
  const acceptance = acceptanceRead.contract();
  const todoReadModel = acceptanceRead.validateTodoReadModel();
  return {
    projection: read.todoIndex,
    todoReadModel,
    leaseIndex: includeLeases ? read.coordinationIndex : null,
    acceptance,
    oracleObservationBasis: acceptance.outcome_requirements
      ? acceptanceRead.oracleBasis() : null,
    projectWorkGuards: (todoIds: readonly string[]) => acceptanceRead.workGuards(todoIds),
  };
}

const LOCAL_COORDINATION_OPERATION_RECEIPT_REQUEST_SCHEMA = "loopx_local_coordination_operation_receipt_request_v0";
const LOCAL_COORDINATION_OPERATION_RECEIPT_RESULT_SCHEMA = "loopx_local_coordination_operation_receipt_result_v0";
const LOCAL_COORDINATION_TODO_SOURCE_REQUEST_SCHEMA = "loopx_local_coordination_todo_source_request_v0";
const LOCAL_COORDINATION_TODO_SOURCE_RESULT_SCHEMA = "loopx_local_coordination_todo_source_result_v0";
const LOCAL_COORDINATION_TODO_COMMIT_CURRENT_REQUEST_SCHEMA = "loopx_local_coordination_todo_commit_current_request_v0";
const LOCAL_COORDINATION_TODO_COMMIT_CURRENT_RESULT_SCHEMA = "loopx_local_coordination_todo_commit_current_result_v0";

/** Read the original canonical Todo projection, never a later provider head. */
export async function readLocalCoordinationTodoSource(
  value: unknown,
  dependencies: LocalAuthorityProviderDependencies = {},
  acquisition?: JsonObject,
): Promise<JsonObject> {
  let sourceAuthority = "canonical_unavailable";
  const failure = (code: string): JsonObject => ({
    schema_version: LOCAL_COORDINATION_TODO_SOURCE_RESULT_SCHEMA,
    status: "failed", reason_code: code, source_authority: sourceAuthority,
    decision_read_from_provider: true, legacy_fallback_used: false,
  });
  const missing = (): JsonObject => ({
    schema_version: LOCAL_COORDINATION_TODO_SOURCE_RESULT_SCHEMA,
    status: "missing", reason_code: "todo_source_terminal_receipt_missing",
    source_authority: sourceAuthority, decision_read_from_provider: true,
    legacy_fallback_used: false,
  });
  try {
    const input = requireJsonObject(value, "historical Todo source request");
    if (!hasExactAuthorityKeys(input, ["schema_version", "runtime_root", "goal_id", "source"]) &&
        !hasExactAuthorityKeys(input, ["schema_version", "runtime_root", "goal_id", "terminal"])) {
      return failure("todo_source_request_invalid");
    }
    if (input.schema_version !== LOCAL_COORDINATION_TODO_SOURCE_REQUEST_SCHEMA ||
        (Object.hasOwn(input, "source") === Object.hasOwn(input, "terminal"))) {
      return failure("todo_source_request_invalid");
    }
    const root = runtimeRoot(input.runtime_root);
    const goalId = requireAuthorityStoreId(input.goal_id, "goal id");
    const store = await openRuntimeStore(root, goalId, dependencies);
    sourceAuthority = sourceAuthorityFor(store);
    const identity = await store.storeIdentity();
    if (identity.status !== "available") return failure("todo_source_store_unavailable");

    let cursor = "";
    let revision = "";
    let operationId: string | null = null;
    let anchorReceipt: JsonObject | null = null;
    let terminalTodoId: string | null = null;
    let terminalAgentId: string | null = null;
    let terminalTurnKey: string | null = null;
    if (acquisition) {
      const {todo_id, owner, idempotency_key} = acquisition;
      const anchor = requireJsonObject(input.source, "lease source");
      if (anchor.source_authority !== sourceAuthority || anchor.store_identity !== identity.store_identity ||
          typeof todo_id !== "string" || typeof owner !== "string" || typeof idempotency_key !== "string") {
        return failure("todo_source_lineage_mismatch");
      }
      operationId = leaseAcquireOperationId({goal_id: goalId, todo_id, owner, idempotency_key});
      const observed = await store.readReceipt(operationId);
      if (observed.status !== "found" || observed.receipts.length !== 1) return missing();
      const row = observed.receipts[0]!;
      const result = requireJsonObject(row.result, "lease acquire result");
      const lease = requireJsonObject(result.lease, "acquired lease");
      if (row.schema_version !== "loopx_canonical_task_lease_acquire_receipt_v0" ||
          row.operation_id !== operationId || row.goal_id !== goalId || result.changed !== true ||
          ["goal_id", "todo_id", "owner", "idempotency_key", "version", "lease_epoch"].some(k => lease[k] !== acquisition[k])) {
        return failure("todo_source_history_mismatch");
      }
      anchorReceipt = row;
      cursor = observed.cursor;
      revision = observed.provider_revision;
    } else if (Object.hasOwn(input, "source")) {
      const anchor = requireJsonObject(input.source, "Todo source anchor");
      if (!hasExactAuthorityKeys(anchor,
        ["source_authority", "store_identity", "provider_revision", "cursor"])) {
        return failure("todo_source_anchor_invalid");
      }
      if (requireAuthorityStoreId(anchor.source_authority, "source authority") !== sourceAuthority ||
          requireAuthorityStoreId(anchor.store_identity, "store identity") !== identity.store_identity) {
        return failure("todo_source_lineage_mismatch");
      }
      revision = requireAuthorityStoreId(anchor.provider_revision, "provider revision");
      cursor = requireAuthorityStoreId(anchor.cursor, "cursor");
    } else {
      const terminal = requireJsonObject(input.terminal, "terminal Todo source");
      if (!hasExactAuthorityKeys(terminal,
        ["source_authority", "store_identity", "todo_id", "agent_id", "completion_turn_key"])) {
        return failure("todo_source_terminal_invalid");
      }
      if (requireAuthorityStoreId(terminal.source_authority, "source authority") !== sourceAuthority ||
          requireAuthorityStoreId(terminal.store_identity, "store identity") !== identity.store_identity) {
        return failure("todo_source_lineage_mismatch");
      }
      terminalTodoId = requireAuthorityStoreId(terminal.todo_id, "todo id");
      terminalAgentId = requireAuthorityStoreId(terminal.agent_id, "agent id");
      terminalTurnKey = requireAuthorityStoreId(terminal.completion_turn_key, "completion turn key");
      for (const closeout of [true, false]) {
        const candidate = completionTurnOperationId({
          goal_id: goalId, todo_id: terminalTodoId, requested_completion_turn_key: terminalTurnKey,
        }, closeout);
        const observed = await store.readReceipt(candidate);
        if (observed.status === "missing") continue;
        if (observed.status !== "found" || observed.receipts.length !== 1) {
          return failure("todo_source_terminal_receipt_invalid");
        }
        const row = observed.receipts[0]!;
        if (row.schema_version !== COORDINATION_TODO_TERMINAL_LIFECYCLE_RECEIPT_SCHEMA ||
            row.operation_id !== candidate || row.goal_id !== goalId ||
            row.todo_id !== terminalTodoId || row.command !== "complete") {
          return failure("todo_source_terminal_receipt_invalid");
        }
        operationId = candidate;
        anchorReceipt = row;
        revision = observed.provider_revision;
        cursor = observed.cursor;
        break;
      }
      if (anchorReceipt === null) return missing();
    }
    let offset: bigint;
    try {
      offset = parseAuthorityCursor(cursor) - 1n;
    } catch {
      return failure("todo_source_anchor_invalid");
    }
    const page = await store.scanCommitted(offset === 0n ? null : offset.toString(), 1);
    if (page.status !== "page" || page.transactions.length !== 1) {
      return failure("todo_source_history_unavailable");
    }
    const transaction = page.transactions[0]!;
    if (transaction.cursor !== cursor || transaction.provider_revision !== revision ||
        (operationId !== null && transaction.operation_id !== operationId) ||
        (anchorReceipt !== null &&
          (transaction.receipts.length !== 1 ||
           canonicalAuthoritySha256(transaction.receipts[0]) !==
             canonicalAuthoritySha256(anchorReceipt)))) {
      return failure("todo_source_history_mismatch");
    }
    const after = await store.storeIdentity();
    if (after.status !== "available" || after.store_identity !== identity.store_identity) {
      return failure("todo_source_lineage_mismatch");
    }
    const {projection, todoReadModel, acceptance, projectWorkGuards} = canonicalTodoCollection(
      transaction.projection, goalId, false,
    );
    let completion: JsonObject | null = null;
    if (anchorReceipt !== null && terminalTodoId !== null) {
      const todo = projection.todos.get(terminalTodoId);
      const result = anchorReceipt.result;
      if (todo?.status !== "done" || todo.no_followup !== true ||
          todo.completion_turn_key !== terminalTurnKey ||
          todo.last_actor_agent_id !== terminalAgentId ||
          typeof result !== "object" || result === null || Array.isArray(result) ||
          (result as JsonObject).completion_identity_key !== terminalTurnKey ||
          typeof (result as JsonObject).completion_receipt_id !== "string" ||
          (result as JsonObject).completion_receipt_id !== todo.completion_receipt_id ||
          typeof (result as JsonObject).completed_at !== "string" ||
          (result as JsonObject).completed_at !== todo.completed_at) {
        return failure("todo_source_terminal_identity_mismatch");
      }
      completion = {
        todo_id: terminalTodoId, agent_id: terminalAgentId,
        completion_turn_key: terminalTurnKey,
        completion_receipt_id: todo.completion_receipt_id,
        completed_at: todo.completed_at,
      };
    }
    const source = {
      source_authority: sourceAuthority, store_identity: identity.store_identity,
      provider_revision: revision, cursor, ...(operationId === null ? {} : {operation_id: operationId}),
    };
    return {
      schema_version: LOCAL_COORDINATION_TODO_SOURCE_RESULT_SCHEMA,
      status: "loaded", goal_id: goalId, source,
      ...(completion === null ? {} : {completion}),
      provider_revision: revision, cursor, store_identity: identity.store_identity,
      todos: projection.todo_ids.map((todoId) => projection.todos.get(todoId)!),
      todo_ids: projection.todo_ids, todo_read_model: todoReadModel,
      ...(hasGoalAcceptanceBasis(acceptance) ? {goal_acceptance_contract: acceptance} : {}),
      ...(configuredGoalChecks(acceptance) ? {goal_acceptance_work_guards: projectWorkGuards(projection.todo_ids)} : {}),
      source_authority: sourceAuthority, decision_read_from_provider: true,
      legacy_fallback_used: false,
    };
  } catch (error) {
    return {...failure("todo_source_read_failed"), ...localAuthorityOpenFailure(error)};
  }
}

/** Exact historical operation readback. It grants no current lease or retry authority. */
export async function readLocalCoordinationOperationReceipt(
  value: unknown,
  dependencies: LocalAuthorityProviderDependencies = {},
): Promise<JsonObject> {
  let sourceAuthority = "canonical_unavailable";
  try {
    const input = requireJsonObject(value, "local coordination operation receipt request");
    if (input.schema_version !== LOCAL_COORDINATION_OPERATION_RECEIPT_REQUEST_SCHEMA) {
      throw new Error("local coordination operation receipt request schema mismatch");
    }
    const root = runtimeRoot(input.runtime_root);
    const goalId = requireAuthorityStoreId(input.goal_id, "goal id");
    const operationId = requireAuthorityStoreId(input.operation_id, "operation id");
    const store = await openRuntimeStore(root, goalId, dependencies);
    sourceAuthority = sourceAuthorityFor(store);
    const receipt = await store.readReceipt(operationId);
    return {schema_version: LOCAL_COORDINATION_OPERATION_RECEIPT_RESULT_SCHEMA,
      goal_id: goalId, operation_id: operationId, ...receipt,
      source_authority: sourceAuthority, decision_read_from_provider: true,
      legacy_fallback_used: false};
  } catch (error) {
    return {schema_version: LOCAL_COORDINATION_OPERATION_RECEIPT_RESULT_SCHEMA,
      status: "failed", reason_code: "invalid_local_coordination_operation_receipt_request",
      reason: error instanceof Error ? error.message : "invalid operation receipt request",
      source_authority: sourceAuthority, decision_read_from_provider: false,
      legacy_fallback_used: false, ...localAuthorityOpenFailure(error)};
  }
}

/** Provider-first exact Todo read. Missing/unavailable state never falls back. */
export async function readLocalCoordinationTodo(
  value: unknown,
  dependencies: LocalAuthorityProviderDependencies = {},
): Promise<JsonObject> {
  let sourceAuthority = "file_v0";
  try {
    const input = requireJsonObject(value, "local coordination Todo read request");
    if (input.schema_version !== LOCAL_COORDINATION_TODO_READ_REQUEST_SCHEMA) {
      throw new Error("local coordination Todo read request schema mismatch");
    }
    const root = runtimeRoot(input.runtime_root);
    const goalId = requireAuthorityStoreId(input.goal_id, "goal id");
    const todoId = requireAuthorityStoreId(input.todo_id, "todo id");
    await requireCanonicalAuthority(root, goalId, "todo_read");
    const store = await openRuntimeStore(root, goalId, dependencies);
    sourceAuthority = sourceAuthorityFor(store);
    const head = await store.loadAuthority();
    if (head.status !== "loaded") {
      return {
        schema_version: LOCAL_COORDINATION_TODO_READ_RESULT_SCHEMA,
        ...head,
        source_authority: sourceAuthority,
        decision_read_from_provider: true,
        legacy_fallback_used: false,
      };
    }
    const projection = indexCoordinationProjectionTodos(head.head, goalId);
    validateCoordinationTodoReadModel(head.head, goalId);
    const todo = projection.todos.get(todoId);
    const acceptance = todo === undefined ? null : acceptanceWorkGuard(head.head, goalId, todoId);
    return {
      schema_version: LOCAL_COORDINATION_TODO_READ_RESULT_SCHEMA,
      status: todo === undefined ? "missing" : "found",
      todo_id: todoId,
      ...(todo === undefined ? {} : { todo }),
      ...(acceptance === null ? {} : {goal_acceptance_guard: acceptance}),
      todo_ids: projection.todo_ids,
      provider_revision: head.provider_revision,
      cursor: head.cursor,
      source_authority: sourceAuthority,
      decision_read_from_provider: true,
      legacy_fallback_used: false,
    };
  } catch (error) {
    return {
      schema_version: LOCAL_COORDINATION_TODO_READ_RESULT_SCHEMA,
      status: "failed",
      reason_code: "invalid_local_coordination_todo_read_request",
      reason: error instanceof Error ? error.message : "invalid Todo read request",
      source_authority: sourceAuthority,
      decision_read_from_provider: true,
      legacy_fallback_used: false,
      ...localAuthorityOpenFailure(error),
      ...canonicalAuthorityRouteFailure(error),
    };
  }
}

/** Provider-first Todo collection read. Missing/unavailable state never falls back. */
export async function listLocalCoordinationTodos(
  value: unknown,
  dependencies: LocalAuthorityProviderDependencies = {},
): Promise<JsonObject> {
  let sourceAuthority = "file_v0";
  try {
    const input = requireJsonObject(value, "local coordination Todo list request");
    if (input.schema_version !== LOCAL_COORDINATION_TODO_LIST_REQUEST_SCHEMA) {
      throw new Error("local coordination Todo list request schema mismatch");
    }
    const readback = input.projection_readback === undefined ? null : decodeProjectionReadback(input.projection_readback);
    if (input.include_leases !== undefined && typeof input.include_leases !== "boolean") {
      throw new Error("include_leases must be a boolean");
    }
    const root = runtimeRoot(input.runtime_root);
    const goalId = requireAuthorityStoreId(input.goal_id, "goal id");
    await requireCanonicalAuthority(root, goalId, "todo_list");
    const store = await openRuntimeStore(root, goalId, dependencies);
    sourceAuthority = sourceAuthorityFor(store);
    const head = await store.loadAuthority();
    if (head.status !== "loaded") {
      return {
        schema_version: LOCAL_COORDINATION_TODO_LIST_RESULT_SCHEMA,
        ...head,
        source_authority: sourceAuthority,
        decision_read_from_provider: true,
        legacy_fallback_used: false,
      };
    }
    const {projection, todoReadModel, leaseIndex, acceptance, oracleObservationBasis, projectWorkGuards} = canonicalTodoCollection(
      head.head, goalId, input.include_leases === true,
    );
    return {
      schema_version: LOCAL_COORDINATION_TODO_LIST_RESULT_SCHEMA,
      status: "loaded",
      ...(readback === null ? {} : {projection_readback: confirmProjectionReadback(readback, head.provider_revision)}),
      todos: projection.todo_ids.map((todoId) => projection.todos.get(todoId)!),
      todo_ids: projection.todo_ids,
      todo_read_model: todoReadModel,
      ...(hasGoalAcceptanceBasis(acceptance) ? {goal_acceptance_contract: acceptance} : {}),
      ...(configuredGoalChecks(acceptance) ? {goal_acceptance_work_guards: projectWorkGuards(projection.todo_ids)} : {}),
      ...(oracleObservationBasis === null ? {} : {goal_acceptance_oracle_observation_basis: oracleObservationBasis}),
      ...(leaseIndex === null ? {} : {
        leases: leaseIndex.lease_todo_ids.map((id) => leaseIndex.leases.get(id)!),
        handoff_mode: head.head.handoff_mode ?? "legacy",
      }),
      provider_revision: head.provider_revision,
      cursor: head.cursor,
      source_authority: sourceAuthority,
      decision_read_from_provider: true,
      legacy_fallback_used: false,
    };
  } catch (error) {
    return {
      schema_version: LOCAL_COORDINATION_TODO_LIST_RESULT_SCHEMA,
      status: "failed",
      reason_code: "invalid_local_coordination_todo_list_request",
      reason: error instanceof Error ? error.message : "invalid Todo list request",
      source_authority: sourceAuthority,
      decision_read_from_provider: true,
      legacy_fallback_used: false,
      ...localAuthorityOpenFailure(error),
      ...canonicalAuthorityRouteFailure(error),
    };
  }
}

const VALID_TODO_COMMIT_WATCH_FIELDS: ReadonlySet<string> = new Set(
  COORDINATION_STATE_CONTRACT.todo_read_record.fields,
);
const TODO_COMMIT_CURRENT_REQUIRED_KEYS = [
  "schema_version", "runtime_root", "goal_id", "todo_id", "provider_revision", "cursor",
] as const;
const TODO_COMMIT_CURRENT_ALLOWED_KEYS: ReadonlySet<string> = new Set([
  ...TODO_COMMIT_CURRENT_REQUIRED_KEYS,
  "operation_id",
  "fields",
]);

function decodeWatchedFields(raw: unknown): readonly string[] | null {
  if (raw === undefined) return null;
  if (!Array.isArray(raw) || raw.length === 0) {
    throw new Error("fields must be a non-empty array of Todo field names");
  }
  const seen = new Set<string>();
  const normalized: string[] = [];
  for (const item of raw) {
    if (typeof item !== "string" || !VALID_TODO_COMMIT_WATCH_FIELDS.has(item)) {
      throw new Error("fields contains an unknown Todo field name");
    }
    if (seen.has(item)) {
      throw new Error("fields must be unique");
    }
    seen.add(item);
    normalized.push(item);
  }
  return normalized.sort(authorityUnicodeCompare);
}

function watchedTodoSnapshotSha(
  todo: JsonObject,
  watchedFields: readonly string[] | null,
): string {
  if (watchedFields === null) {
    return canonicalAuthoritySha256(todo);
  }
  const snapshot: JsonObject = {};
  for (const field of watchedFields) {
    snapshot[field] = Object.hasOwn(todo, field) ? [true, todo[field]] : [false, null];
  }
  return canonicalAuthoritySha256(snapshot);
}

function transactionTouchesTodo(
  tx: AuthorityStoreCommittedTransaction,
  todoId: string,
): boolean {
  const todoTarget = `todo:${todoId}`;
  for (const receipt of tx.receipts) {
    if (receipt.todo_id === todoId) return true;
    if (Array.isArray(receipt.targets) && receipt.targets.includes(todoTarget)) return true;
    const nested = receipt.result;
    if (nested && typeof nested === "object" && !Array.isArray(nested)) {
      const nestedObj = nested as JsonObject;
      if (nestedObj.todo_id === todoId) return true;
      if (Array.isArray(nestedObj.archived_todo_ids) && nestedObj.archived_todo_ids.includes(todoId)) {
        return true;
      }
    }
    const writeback = receipt.writeback;
    if (writeback && typeof writeback === "object" && !Array.isArray(writeback)) {
      if ((writeback as JsonObject).todo_id === todoId) return true;
    }
  }
  for (const event of tx.events) {
    if (event.todo_id === todoId) return true;
    if (Array.isArray(event.targets) && event.targets.includes(todoTarget)) return true;
  }
  return false;
}

function receiptProvesWatchedFieldsUntouched(
  receipt: JsonObject,
  todoId: string,
  watchedSet: ReadonlySet<string>,
): boolean {
  if (
    receipt.schema_version === COORDINATION_TODO_UPDATE_RECEIPT_SCHEMA &&
    receipt.todo_id === todoId
  ) {
    if (
      !Array.isArray(receipt.written_fields) ||
      receipt.written_fields.some((field) => typeof field !== "string")
    ) {
      return false;
    }
    if (receipt.monitor_poll_transition !== undefined && watchedSet.has("next_due_at")) {
      return false;
    }
    return !(receipt.written_fields as string[]).some((field) => watchedSet.has(field));
  }
  const nested = receipt.result;
  if (nested && typeof nested === "object" && !Array.isArray(nested)) {
    const nestedObj = nested as JsonObject;
    if (
      receipt.schema_version === COORDINATION_TODO_CLAIM_RECEIPT_SCHEMA &&
      nestedObj.todo_id === todoId
    ) {
      if (watchedSet.has("claimed_by")) return false;
      if (
        nestedObj.replan_obligation_id !== undefined &&
        watchedSet.has("replan_obligation_id")
      ) {
        return false;
      }
      const todoMutated = nestedObj.todo_changed !== false && nestedObj.changed !== false;
      if (todoMutated && watchedSet.has("updated_at")) return false;
      return true;
    }
    if (
      receipt.schema_version === CANONICAL_TASK_LEASE_TRANSFER_RECEIPT_SCHEMA &&
      nestedObj.transfer_claim === true &&
      nestedObj.todo_id === todoId
    ) {
      if (watchedSet.has("claimed_by")) return false;
      if (
        nestedObj.todo_changed !== false &&
        (watchedSet.has("updated_at") || watchedSet.has("last_actor_agent_id"))
      ) {
        return false;
      }
      return true;
    }
  }
  return false;
}

function transactionSupersedesTodo(
  tx: AuthorityStoreCommittedTransaction,
  goalId: string,
  todoId: string,
  watchedFields: readonly string[] | null,
  watchedSet: ReadonlySet<string> | null,
  anchorTargetSha: string,
): boolean {
  if (watchedFields === null || watchedSet === null) {
    return transactionTouchesTodo(tx, todoId);
  }
  const txTodo = indexCoordinationProjectionTodos(tx.projection, goalId).todos.get(todoId);
  if (txTodo === undefined || watchedTodoSnapshotSha(txTodo, watchedFields) !== anchorTargetSha) {
    return true;
  }
  if (!transactionTouchesTodo(tx, todoId)) {
    return false;
  }
  if (tx.receipts.length === 0) {
    return true;
  }
  return tx.receipts.some(
    (receipt) => !receiptProvesWatchedFieldsUntouched(receipt, todoId, watchedSet),
  );
}

/** Check whether a committed Todo transaction is still the latest commit touching that Todo
 * (or, when ``fields`` is provided, the latest commit writing any of those fields on that Todo).
 * Unrelated Goal Todo mutations advance Goal provider_revision without superseding this Todo. */
export async function readLocalCoordinationTodoCommitCurrent(
  value: unknown,
  dependencies: LocalAuthorityProviderDependencies = {},
): Promise<JsonObject> {
  let sourceAuthority = "canonical_unavailable";
  const unavailable = (code: string, reason: string): JsonObject => ({
    schema_version: LOCAL_COORDINATION_TODO_COMMIT_CURRENT_RESULT_SCHEMA,
    status: "unavailable",
    reason_code: code,
    reason,
    source_authority: sourceAuthority,
    decision_read_from_provider: true,
    legacy_fallback_used: false,
  });
  try {
    const input = requireJsonObject(value, "local coordination Todo commit check request");
    const keys = Object.keys(input);
    if (
      keys.some((key) => !TODO_COMMIT_CURRENT_ALLOWED_KEYS.has(key)) ||
      TODO_COMMIT_CURRENT_REQUIRED_KEYS.some((key) => !Object.hasOwn(input, key))
    ) {
      return unavailable("todo_commit_check_request_invalid", "invalid Todo commit check request keys");
    }
    if (input.schema_version !== LOCAL_COORDINATION_TODO_COMMIT_CURRENT_REQUEST_SCHEMA) {
      return unavailable("todo_commit_check_request_invalid", "Todo commit check request schema mismatch");
    }
    const root = runtimeRoot(input.runtime_root);
    const goalId = requireAuthorityStoreId(input.goal_id, "goal id");
    const todoId = requireAuthorityStoreId(input.todo_id, "todo id");
    const revision = requireAuthorityStoreId(input.provider_revision, "provider revision");
    const cursor = requireAuthorityStoreId(input.cursor, "cursor");
    const operationId = input.operation_id === undefined
      ? null
      : requireAuthorityStoreId(input.operation_id, "operation id");
    let watchedFields: readonly string[] | null;
    try {
      watchedFields = decodeWatchedFields(input.fields);
    } catch (error) {
      return unavailable(
        "todo_commit_check_request_invalid",
        error instanceof Error ? error.message : "invalid Todo commit check fields",
      );
    }
    const watchedSet = watchedFields === null ? null : new Set(watchedFields);
    await requireCanonicalAuthority(root, goalId, "todo_read");
    const store = await openRuntimeStore(root, goalId, dependencies);
    sourceAuthority = sourceAuthorityFor(store);

    const identityBefore = await store.storeIdentity();
    if (identityBefore.status !== "available") {
      return unavailable("todo_commit_store_unavailable", "authority store identity is unavailable");
    }
    let head = await store.loadAuthority();
    if (head.status !== "loaded") {
      return unavailable("todo_commit_head_unavailable", "canonical authority head is unavailable");
    }
    let commitCursor: bigint;
    let headCursor: bigint;
    try {
      commitCursor = parseAuthorityCursor(cursor);
      headCursor = parseAuthorityCursor(head.cursor);
    } catch {
      return unavailable("todo_commit_cursor_invalid", "invalid authority cursor");
    }
    if (commitCursor > headCursor) {
      return unavailable("todo_commit_cursor_ahead_of_head", "commit cursor is ahead of authority head");
    }
    const offset = commitCursor - 1n;
    const anchorPage = await store.scanCommitted(offset === 0n ? null : offset.toString(), 1);
    if (anchorPage.status !== "page" || anchorPage.transactions.length !== 1) {
      return unavailable("todo_commit_history_unavailable", "committed transaction anchor is unavailable");
    }
    const anchorTx = anchorPage.transactions[0]!;
    if (
      anchorTx.cursor !== cursor ||
      anchorTx.provider_revision !== revision ||
      (operationId !== null && anchorTx.operation_id !== operationId)
    ) {
      return unavailable("todo_commit_history_mismatch", "committed transaction anchor does not match");
    }
    const anchorTodo = indexCoordinationProjectionTodos(anchorTx.projection, goalId).todos.get(todoId);
    if (anchorTodo === undefined) {
      return unavailable("todo_commit_target_missing", "target Todo is absent from committed anchor");
    }
    const anchorTargetSha = watchedTodoSnapshotSha(anchorTodo, watchedFields);

    const superseded = (
      observedHead: {provider_revision: string; cursor: string},
      supersededByCursor: string | null,
      supersededByOperationId: string | null,
    ): JsonObject => ({
      schema_version: LOCAL_COORDINATION_TODO_COMMIT_CURRENT_RESULT_SCHEMA,
      status: "superseded",
      goal_id: goalId,
      todo_id: todoId,
      provider_revision: observedHead.provider_revision,
      cursor: observedHead.cursor,
      ...(supersededByCursor === null ? {} : {superseded_by_cursor: supersededByCursor}),
      ...(supersededByOperationId === null ? {} : {superseded_by_operation_id: supersededByOperationId}),
      source_authority: sourceAuthority,
      decision_read_from_provider: true,
      legacy_fallback_used: false,
    });

    let scannedCursor = cursor;
    for (let pass = 0; pass < 8; pass += 1) {
      const headTodo = indexCoordinationProjectionTodos(head.head, goalId).todos.get(todoId);
      if (headTodo === undefined || watchedTodoSnapshotSha(headTodo, watchedFields) !== anchorTargetSha) {
        return superseded(head, null, null);
      }
      if (head.cursor !== scannedCursor) {
        let after: string | null = scannedCursor;
        while (true) {
          const page = await store.scanCommitted(after, 128);
          if (page.status !== "page") {
            return unavailable("todo_commit_scan_unavailable", "committed transaction scan failed");
          }
          if (page.transactions.length === 0) break;
          for (const tx of page.transactions) {
            if (transactionSupersedesTodo(tx, goalId, todoId, watchedFields, watchedSet, anchorTargetSha)) {
              return superseded(head, tx.cursor, tx.operation_id);
            }
            scannedCursor = tx.cursor;
          }
          if (!page.has_more || page.next_cursor === null) break;
          after = page.next_cursor;
        }
      }
      const finalHead = await store.loadAuthority();
      const identityAfter = await store.storeIdentity();
      if (
        identityAfter.status !== "available" ||
        identityAfter.store_identity !== identityBefore.store_identity ||
        finalHead.status !== "loaded"
      ) {
        return unavailable("todo_commit_lineage_mismatch", "authority store incarnation changed during check");
      }
      if (finalHead.cursor === scannedCursor && (scannedCursor !== cursor || finalHead.provider_revision === revision)) {
        const finalHeadTodo = indexCoordinationProjectionTodos(finalHead.head, goalId).todos.get(todoId);
        if (finalHeadTodo === undefined || watchedTodoSnapshotSha(finalHeadTodo, watchedFields) !== anchorTargetSha) {
          return superseded(finalHead, null, null);
        }
        return {
          schema_version: LOCAL_COORDINATION_TODO_COMMIT_CURRENT_RESULT_SCHEMA,
          status: "current",
          goal_id: goalId,
          todo_id: todoId,
          provider_revision: finalHead.provider_revision,
          cursor: finalHead.cursor,
          source_authority: sourceAuthority,
          decision_read_from_provider: true,
          legacy_fallback_used: false,
        };
      }
      head = finalHead;
    }
    return unavailable("todo_commit_head_moving", "authority head kept advancing while checking Todo ownership");
  } catch (error) {
    return {
      schema_version: LOCAL_COORDINATION_TODO_COMMIT_CURRENT_RESULT_SCHEMA,
      status: "failed",
      reason_code: "todo_commit_check_failed",
      reason: error instanceof Error ? error.message : "Todo commit ownership check failed",
      source_authority: sourceAuthority,
      decision_read_from_provider: false,
      legacy_fallback_used: false,
      ...localAuthorityOpenFailure(error),
      ...canonicalAuthorityRouteFailure(error),
    };
  }
}
