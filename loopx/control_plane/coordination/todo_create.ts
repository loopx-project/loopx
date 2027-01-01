import {todoDoneResumeTargetId, todoDoneTargetRejection} from "../todos/resume_condition.ts";
import {planTodoCreationPriority} from "../todos/priority.ts";
import {planMonitorSchedule} from "../todos/monitor_metadata.ts";
import {AUTHORITY_SOURCE_CHANGED, requireReviewedRegistrySha256, uncheckedAuthoritySource, type AuthoritySourceCheck} from "./authority_source.ts";
import type { JsonObject } from "../effect_program.ts";
import {CoordinationCommandReceipt} from "./command_receipt.ts";
import type { AuthorityStore } from "./authority_store.ts";
import {
  AuthorityStoreProtocolError,
  canonicalAuthorityObject,
  canonicalAuthoritySha256,
  requireAuthorityStoreId,
} from "./authority_store_codec.ts";
import {normalizeRegisteredTodoAgents, normalizeTodoAgent} from "./todo_agents.ts";
import {
  TODO_DOMAIN_ITEM_SCHEMA,
  canonicalTodoDomainRecord,
} from "./coordination_state_contract.ts";
import {materializeTodoRecordForSchema} from "./todo_presentation.ts";
import {
  indexCoordinationProjection,
  prepareCoordinationProjectionCommit,
  validateCoordinationTodoReadModel,
} from "./coordination_projection.ts";

export const COORDINATION_TODO_CREATE_RESULT_SCHEMA =
  "loopx_coordination_todo_create_result_v0";
export const COORDINATION_TODO_CREATE_RECEIPT_SCHEMA =
  "loopx_coordination_todo_create_receipt_v0";

export interface CoordinationTodoCreateInput {
  readonly goal_id: string;
  readonly todo: JsonObject;
  readonly actor_agent_id: string | null;
  readonly registered_agents: readonly string[];
  readonly operation_id: string;
  readonly dry_run: boolean;
  readonly expected_provider_revision?: string;
  readonly observed_at?: string;
  readonly expected_registry_sha256?: string;
  readonly now: Date;
}

export type CoordinationTodoCreateResult = JsonObject & {
  readonly schema_version: typeof COORDINATION_TODO_CREATE_RESULT_SCHEMA;
};

function failure(code: string, reason: string, detail: JsonObject = {}): CoordinationTodoCreateResult {
  return {
    ...detail,
    schema_version: COORDINATION_TODO_CREATE_RESULT_SCHEMA,
    status: "failed",
    reason_code: code,
    reason,
  };
}

/** Decode the creation owner's existing receipt without reading current state. */
export function decodeCoordinationTodoCreateReceipt(original: JsonObject, todoId: string) {
  const todo = canonicalAuthorityObject(original.todo, "created Todo receipt");
  if (original.schema_version !== COORDINATION_TODO_CREATE_RECEIPT_SCHEMA ||
      original.todo_id !== todoId || todo.todo_id !== todoId) {
    throw new AuthorityStoreProtocolError("created Todo receipt identity mismatch");
  }
  return {fields: {todo_id: original.todo_id, todo, original_receipt: original}, changed: true};
}

function createReceipt(input: CoordinationTodoCreateInput, requestSha: string) {
  return new CoordinationCommandReceipt({result_schema: COORDINATION_TODO_CREATE_RESULT_SCHEMA,
    identity: {schema_version: COORDINATION_TODO_CREATE_RECEIPT_SCHEMA,
      operation_id: input.operation_id, goal_id: input.goal_id, todo_id: String(input.todo.todo_id),
      request_sha256: requestSha}, failure,
    decode(original) {
      const decoded = decodeCoordinationTodoCreateReceipt(original, String(input.todo.todo_id));
      // The request hash binds intent. The receipt must also describe the
      // original validator, even if a later update has replaced it.
      const created = decoded.fields.todo;
      if (created.completion_validation_required !== input.todo.completion_validation_required ||
          created.completion_validation_sha256 !== input.todo.completion_validation_sha256 ||
          created.completion_validation_revision !== input.todo.completion_validation_revision) {
        throw new AuthorityStoreProtocolError("created Todo receipt validation binding mismatch");
      }
      return decoded;
    }});
}

function normalizeCreateInput(rawInput: CoordinationTodoCreateInput,
  claimPolicy: "actor_owned" | "registered_peer_handoff" = "actor_owned"): CoordinationTodoCreateInput {
  const todo = canonicalTodoDomainRecord(rawInput.todo, "Todo create record");
  const input = {
    ...rawInput,
    goal_id: requireAuthorityStoreId(rawInput.goal_id, "goal id"),
    operation_id: requireAuthorityStoreId(rawInput.operation_id, "operation id"),
    todo,
    actor_agent_id: rawInput.actor_agent_id === null
      ? null : normalizeTodoAgent(rawInput.actor_agent_id, "actor_agent_id"),
    registered_agents: normalizeRegisteredTodoAgents(rawInput.registered_agents),
  };
  if (typeof input.dry_run !== "boolean") {
    throw new AuthorityStoreProtocolError("dry_run must be a boolean");
  }
  if (!(input.now instanceof Date) || Number.isNaN(input.now.valueOf())) {
    throw new AuthorityStoreProtocolError("now must be a valid Date");
  }
  if (input.expected_provider_revision !== undefined) {
    requireAuthorityStoreId(input.expected_provider_revision, "expected provider revision");
  }
  if (input.expected_registry_sha256 !== undefined) {
    requireReviewedRegistrySha256(input.expected_registry_sha256);
  }
  if (todo.status === "done" || todo.archive_state !== "active") {
    throw new AuthorityStoreProtocolError(
      "Todo create requires an active record that is not already done",
    );
  }
  if (todo.claimed_by !== undefined) {
    const owner = normalizeTodoAgent(todo.claimed_by, "todo.claimed_by");
    if (!input.registered_agents.includes(owner)) {
      throw new AuthorityStoreProtocolError("Todo claim owner is not registered");
    }
    if (input.actor_agent_id !== null && input.actor_agent_id !== owner && claimPolicy !== "registered_peer_handoff") {
      throw new AuthorityStoreProtocolError("claimed Todo create requires actor to match owner");
    }
  }
  if (input.actor_agent_id !== null && !input.registered_agents.includes(input.actor_agent_id)) {
    throw new AuthorityStoreProtocolError("actor_agent_id is not registered for this goal");
  }
  return input;
}

function semanticDuplicateResult(
  todo: JsonObject,
  duplicate: JsonObject,
  providerRevision: unknown,
  cursor: unknown,
  identityDescription = "role/text",
): CoordinationTodoCreateResult {
  const ignored = new Set(["schema_version", "todo_id", "created_by", "last_actor_agent_id", "created_at", "updated_at"]);
  const mismatch = Object.entries(todo).find(([field, value]) =>
    !ignored.has(field) && !(
      // The legacy Markdown read model omits an empty capabilities list;
      // public Todo normalization projects the same absence as [].
      field === "required_capabilities" && Array.isArray(value) && value.length === 0 &&
      duplicate[field] === undefined
    ) && (duplicate[field] === undefined ||
      canonicalAuthoritySha256(value) !== canonicalAuthoritySha256(duplicate[field]))
  );
  if (mismatch !== undefined) {
    return failure(
      "todo_semantic_duplicate_conflict",
      `an active Todo with the same ${identityDescription} has different ${mismatch[0]}; use Todo update`,
      {todo_id: duplicate.todo_id},
    );
  }
  return {
    schema_version: COORDINATION_TODO_CREATE_RESULT_SCHEMA,
    status: "no_change",
    changed: false,
    todo_id: duplicate.todo_id,
    todo: duplicate,
    provider_revision: providerRevision,
    cursor,
  };
}

function createCandidate(
  input: CoordinationTodoCreateInput,
  readModelSchema: unknown,
): JsonObject {
  const priority = planTodoCreationPriority({text: input.todo.text,
    task_class: input.todo.task_class, status: input.todo.status,
    ...(Object.hasOwn(input.todo, "priority") ? {priority: input.todo.priority} : {})});
  const candidate: JsonObject = {
    ...input.todo,
    ...priority,
    schema_version: TODO_DOMAIN_ITEM_SCHEMA,
    created_by: input.actor_agent_id,
    last_actor_agent_id: input.actor_agent_id,
    created_at: input.observed_at ?? input.now.toISOString(),
    updated_at: input.now.toISOString().replace(/\.\d{3}Z$/u, "Z"),
  };
  if (priority.priority === null) { delete candidate.priority; delete candidate.title; }
  const domainCreated = canonicalTodoDomainRecord(candidate, "created Todo");
  return materializeTodoRecordForSchema(domainCreated, readModelSchema, "created Todo");
}

/** In-process create planning for a caller-owned canonical transaction. Never
 * commits or authorizes the enclosing operation; single create and Monitor
 * batches share record admission, attribution and semantic duplicate rules. */
export function planCoordinationTodoCreate(
  rawInput: CoordinationTodoCreateInput,
  todos: ReadonlyMap<string, JsonObject>,
  readModelSchema: unknown,
  identity: "role_text" | "role_target" | "operation_lane" = "role_text",
  claimPolicy: "actor_owned" | "registered_peer_handoff" = "actor_owned",
): CoordinationTodoCreateResult {
  const input = normalizeCreateInput(rawInput, claimPolicy);
  const candidate = createCandidate(input, readModelSchema);
  const active = [...todos.values()].filter((todo) =>
    todo.role === input.todo.role && todo.archive_state === "active" &&
    todo.status !== "done" && todo.status !== "deferred");
  const textDuplicate = identity === "role_text"
    ? active.find((todo) => todo.text === candidate.text)
    : undefined;
  if (textDuplicate !== undefined) {
    return semanticDuplicateResult(candidate, textDuplicate, null, null);
  }
  if (identity === "role_target" &&
      (typeof candidate.target_key !== "string" || candidate.target_key.length === 0)) {
    return failure("todo_target_identity_missing", "target-key Todo identity requires target_key");
  }
  const targetDuplicates = identity === "role_target"
    ? active.filter((todo) => todo.target_key === candidate.target_key)
    : [];
  if (targetDuplicates.length > 1) {
    return failure("todo_semantic_duplicate_ambiguous",
      "multiple active Todos have the same role/target_key");
  }
  if (targetDuplicates.length === 1) {
    return semanticDuplicateResult(candidate, targetDuplicates[0]!, null, null, "role/target_key");
  }
  if (todos.has(String(input.todo.todo_id))) {
    return failure("todo_already_exists", "Todo id already exists in canonical authority", {todo_id: input.todo.todo_id});
  }
  const target = todoDoneResumeTargetId(candidate.resume_when);
  const retired = target && todoDoneTargetRejection(todos.get(target));
  if (retired) return failure(retired.code, retired.reason);
  return {schema_version: COORDINATION_TODO_CREATE_RESULT_SCHEMA, status: "planned",
    changed: true, todo_id: input.todo.todo_id, todo: candidate};
}

async function commitCreate(
  store: AuthorityStore,
  input: CoordinationTodoCreateInput,
  requestSha: string,
  head: Extract<Awaited<ReturnType<AuthorityStore["loadAuthority"]>>, {status: "loaded"}>,
  created: JsonObject,
  todoId: string,
): Promise<CoordinationTodoCreateResult> {
  const commit = prepareCoordinationProjectionCommit({
    goal_id: input.goal_id,
    operation_id: input.operation_id,
    expected_provider_revision: head.provider_revision,
    projection: head.head,
    mutations: [{kind: "todo_upsert", todo: created}],
  });
  commit.receipts = [{
    schema_version: COORDINATION_TODO_CREATE_RECEIPT_SCHEMA,
    operation_id: input.operation_id,
    goal_id: input.goal_id,
    request_sha256: requestSha,
    todo_id: todoId,
    todo: created,
  }];
  return createReceipt(input, requestSha).commit(store, commit);
}

/** Create one canonical work item through the provider transaction and outbox. */
export async function executeCoordinationTodoCreate(
  store: AuthorityStore,
  rawInput: CoordinationTodoCreateInput,
  authoritySourcesCurrent: AuthoritySourceCheck = uncheckedAuthoritySource,
): Promise<CoordinationTodoCreateResult> {
  let input: CoordinationTodoCreateInput;
  try {
    input = normalizeCreateInput(rawInput);
  } catch (error) {
    return failure(
      "invalid_coordination_todo_create",
      error instanceof Error ? error.message : "invalid Todo create",
    );
  }

  const requestSha = canonicalAuthoritySha256({
    goal_id: input.goal_id,
    todo: input.todo,
    actor_agent_id: input.actor_agent_id,
    dry_run: input.dry_run,
    ...(input.expected_provider_revision === undefined ? {} :
      {expected_provider_revision: input.expected_provider_revision}),
    ...(input.expected_registry_sha256 === undefined ? {} :
      {expected_registry_sha256: input.expected_registry_sha256}),
  });
  const receipt = createReceipt(input, requestSha);
  const existing = await receipt.read(store);
  if (existing !== null) return existing;

  if (!await authoritySourcesCurrent()) return failure(AUTHORITY_SOURCE_CHANGED.code, AUTHORITY_SOURCE_CHANGED.reason);
  const observation = await receipt.observe(store);
  if (observation.kind === "receipt") return observation.result;
  const head = observation.authority;
  if (head.status !== "loaded") {
    return {schema_version: COORDINATION_TODO_CREATE_RESULT_SCHEMA, ...head};
  }
  // Bind the caller's reviewed head before planning; commitCreate retains the
  // same head in the provider CAS. Historical receipt recovery above wins.
  if (input.expected_provider_revision !== undefined &&
      input.expected_provider_revision !== head.provider_revision) {
    return failure("provider_revision_mismatch", "Current revision changed; inspect again before continuing",
      {current_provider_revision: head.provider_revision});
  }
  let projection: ReturnType<typeof indexCoordinationProjection>;
  try {
    projection = indexCoordinationProjection(head.head, input.goal_id);
    validateCoordinationTodoReadModel(head.head, input.goal_id);
  } catch (error) {
    return failure(
      "invalid_coordination_projection",
      error instanceof Error ? error.message : "invalid coordination projection",
    );
  }
  const todoId = requireAuthorityStoreId(input.todo.todo_id, "todo id");
  const readModel = canonicalAuthorityObject(head.head.todo_read_model, "Todo read model");
  const plan = planCoordinationTodoCreate(input, projection.todos, readModel.schema_version);
  if (!await authoritySourcesCurrent()) return failure(AUTHORITY_SOURCE_CHANGED.code, AUTHORITY_SOURCE_CHANGED.reason);
  if (plan.status !== "planned") return {...plan, provider_revision: head.provider_revision, cursor: head.cursor};
  // An implicit due time belongs to a new record. Duplicate matching compares
  // the submitted configuration and respects any explicitly requested due time.
  const planned = canonicalAuthorityObject(plan.todo, "created Todo");
  const needsInitialDue = planned.role === "agent" && planned.task_class === "continuous_monitor" &&
    planned.next_due_at == null && planned.cadence != null;
  const initialDue = needsInitialDue
    ? planMonitorSchedule(input.now.toISOString(), planned.cadence).next_due_at : null;
  const created = initialDue === null ? planned : {...planned, next_due_at: initialDue};
  if (input.dry_run) {
    return {
      schema_version: COORDINATION_TODO_CREATE_RESULT_SCHEMA,
      status: "planned",
      changed: true,
      dry_run: true,
      todo_id: todoId,
      todo: created,
      provider_revision: head.provider_revision,
      cursor: head.cursor,
    };
  }
  return commitCreate(store, input, requestSha, head, created, todoId);
}
