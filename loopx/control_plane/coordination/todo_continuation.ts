/** Explicit cross-agent, cross-session continuation over the current Todo.
 * This is a local workflow note, not a history, search or ownership protocol.
 * Phase 1: same-machine, different registered agents.
 *
 * Stage A supports two handoff styles:
 * - Legacy: rationale + source_refs (manual, compact)
 * - Rich context: work_summary + structured fields (approaches_tried,
 *   next_steps, files_touched, key_decisions, open_questions)
 * Both produce a typed continuation note validated by the shared
 * continuation_note.ts predicate. The rich form lets a source agent dump
 * complete working context so the target agent does not need to re-explain
 * what was done, what failed, and what comes next.
 */
import {realpath, stat} from "node:fs/promises";
import {isAbsolute, resolve, relative} from "node:path";
import type {JsonObject} from "../effect_program.ts";
import {DEFAULT_TASK_LEASE_TTL_SECONDS, LEASE_WORKSPACE_DIVERGENCE} from "../work_items/task_lease_record.ts";
import {matchesObservedLeaseWorkspace, observeLeaseWorktree, sameLeaseWorkspace} from "../work_items/task_lease_workspace.ts";
import type {AuthorityStore} from "./authority_store.ts";
import {canonicalAuthorityObject, canonicalAuthoritySha256, requireAuthorityStoreId} from "./authority_store_codec.ts";
import {indexCoordinationProjection, validateCoordinationTodoReadModel} from "./coordination_projection.ts";
import {executeCoordinationTodoUpdate, idleDraftOperation} from "./todo_update.ts";
import {decodeTaskLeaseProof} from "./task_lease_proof.ts";
import {continuationExecutionAuthority, sealLeasedContinuationAdoption} from "./continuation_adoption.ts";
import {COORDINATION_TODO_CLAIM_RECEIPT_SCHEMA, executeCoordinationTodoClaim, todoClaimRequestIdentity} from "./todo_claim.ts";
import {claimExecutionKey, claimExecutionProof, prepareClaimExecution, type ClaimWorkspaceObserver} from "./claim_execution.ts";
import {registryAuthoritySourceCheck, requireReviewedRegistrySha256} from "./authority_source.ts";
import {canonicalTaskLease} from "./task_lease_state.ts";
import {leaseVersion, leaseIsActive} from "../work_items/task_lease_acquire.ts";
import {executeCanonicalTaskLeaseLifecycle} from "./task_lease_lifecycle.ts";
import {goalObjectiveWorkGuard} from "../goals/goal_objective.ts";
import {todoExecutionDependencyRejection} from "./todo_execution_dependency.ts";
import {planLeaseClaimTransfer} from "./lease_claim_transfer.ts";
import {
  CONTINUATION_NOTE_MARKER,
  buildContinuationNote,
  computeContinuationTodoFacts,
  validateContinuationNote,
  validateRawContext,
  type ContinuationNoteContext,
  type ContinuationNoteValidation,
  CONTEXT_ROOT_KEYS,
} from "./continuation_note.ts";

const accepted = new Set(["applied", "replayed", "recovered", "no_change"]);
const reject = (reason_code: string, reason: string): JsonObject =>
  ({ok: false, status: "rejected", reason_code, reason});

function bounded(value: unknown, name: string, max: number): string {
  if (typeof value !== "string" || !value.trim() || value.length > max) {
    throw new Error(`${name} must be non-empty text of at most ${max} characters`);
  }
  return value;
}

// Excludes claimed_by so handoff verification ignores the expected ownership transfer.
function stableFacts(todo: JsonObject): string {
  const copy = {...todo};
  for (const key of ["note", "updated_at", "last_actor_agent_id", "claimed_by"]) delete copy[key];
  return canonicalAuthoritySha256(copy);
}

async function availability(workspace: unknown, artifacts: unknown, retainedWorkspace: unknown) {
  if (typeof workspace !== "string" || !isAbsolute(workspace)) throw new Error("workspace must be absolute");
  if (!Array.isArray(artifacts) || artifacts.length > 8) throw new Error("at most eight artifacts are supported");
  const inspect = async (path: string, directory: boolean) => {
    try { const info = await stat(path); return directory ? info.isDirectory() : info.isFile(); }
    catch (error) { if (["ENOENT", "ENOTDIR"].includes((error as NodeJS.ErrnoException).code ?? "")) return false; throw error; }
  };
  const workspaceAvailable = await inspect(workspace, true);
  const rows = [];
  for (const value of artifacts) {
    const ref = bounded(value, "artifact", 240);
    if (isAbsolute(ref) || relative(workspace, resolve(workspace, ref)).split(/[\\/]/u).includes("..")) {
      throw new Error("artifacts must be workspace-relative paths");
    }
    rows.push({ref, available: await inspect(resolve(workspace, ref), false)});
  }
  // Context can travel without moving the execution lease. Keep this local
  // observation out of the receipt and refresh it even on adoption replay.
  const match = retainedWorkspace == null ? {} : {workspace_matches: workspaceAvailable &&
    await matchesObservedLeaseWorkspace(retainedWorkspace, () => observeLeaseWorktree(workspace))};
  return {workspace_available: workspaceAvailable, ...match, artifacts: rows,
    ready: workspaceAvailable && rows.every(row => row.available)};
}

const requestFields = ["goal_id", "todo_id", "agent_id", "registered_agents", "action",
    "session_id", "operation_id", "expected_provider_revision", "workspace", "artifacts",
    "target_agent_id", "runtime_root"];

function buildContextFromInput(input: JsonObject): ContinuationNoteContext {
  // Two supported shapes:
  //   1. CLI path: context wrapped in input.context (dedicated field).
  //      Only context-only keys are allowed — operational keys (action,
  //      agent_id, goal_id, etc.) are REJECTED, not ignored. This is the
  //      security boundary: a context file cannot override command,
  //      identity, or authority metadata.
  //   2. Direct TypeScript callers: context fields passed flat (backward
  //      compat with unit tests). Request keys are allowed but only
  //      context keys are extracted.
  const contextKeys = CONTEXT_ROOT_KEYS;
  const requestKeys = new Set([...requestFields, "handoff_format", "lease_proof"]);
  // Resolve the raw context source.
  let rawContext: JsonObject;
  if (input.context !== undefined) {
    // CLI path: context is in the dedicated field. Validate it is an object.
    if (typeof input.context !== "object" || input.context === null || Array.isArray(input.context)) {
      throw new Error("context must be a JSON object with context-only fields (work_summary, rationale, etc.)");
    }
    rawContext = input.context as JsonObject;
    validateRawContext(rawContext);
    return rawContext;
  } else {
    // Backward compat: flat fields. Allow both context and request keys.
    rawContext = input;
    for (const key of Object.keys(rawContext)) {
      if (!contextKeys.has(key) && !requestKeys.has(key)) {
        throw new Error(`unknown context field: ${key}`);
      }
    }
  }
  // Extract only the context fields.
  const context: JsonObject = {};
  for (const key of contextKeys) {
    if (key in rawContext) context[key] = rawContext[key];
  }
  // Validate the extracted context against the closed bounded schema. This
  // throws on the first violation — wrong type, bounds overflow, unknown
  // nested key, or missing required field — so the producer can never
  // silently sanitize bad input into a smaller but legal note.
  validateRawContext(context);
  // All fields are already validated — pass them through directly without
  // any second sanitization. The producer's output shape is guaranteed to
  // match what validateContinuationNote() will see later.
  return context;
}

type InspectionAction = "inspect_with_proof" | "resolve_execution" | "review_transfer" |
  "restore_inputs" | "inspect_from_receiver" | "prepare_if_agreed" | "request_note" | "review_adoption";

// Only the full local inspection can suggest a lookup. A durable question
// link says nothing about graph availability or which trial a finding covers.
function evidenceReview(todo: JsonObject, step: InspectionAction): JsonObject {
  if (!Array.isArray(todo.explore_result_node_refs) || !todo.explore_result_node_refs.length) return {};
  if (step === "prepare_if_agreed") {
    return {evidence_review: "For an agreed handoff, confirm new questions in the Todo's explore_result_node_refs before preparing. " +
      "Save the question, finding, trial basis and result references in source_refs. At settlement cite recorded findings without resubmitting them."};
  }
  if (step === "review_adoption") {
    return {evidence_review: "A current note can predate later findings. If Explore is available, use loopx explore turn-context " +
      "--goal-id <goal> --agent-id <agent> --todo-id <todo> --result-node <linked-question>. " +
      "Find the original finding_id. Check later evidence_refs against both the trial basis and result across pages. " +
      "The first result may cover another trial. Leave missing evidence unverified."};
  }
  return {};
}

function failedAttempts(context?: ContinuationNoteContext) {
  return context?.approaches_tried?.filter(row => row.outcome === "failed").length ?? null;
}

/** Build a local owner draft only. Never infer structured history from prose.
 * After a lost response the original summary can only reconstruct the request
 * at its OLD revision. The update receipt must match or its CAS will fail. */
function draftContext(todo: JsonObject, supplement: unknown, replay: boolean, session: string) {
  const context = supplement === undefined ? {} : canonicalAuthorityObject(supplement, "draft context");
  let original = todo.note;
  if (replay) {
    const current = validateContinuationNote(original, computeContinuationTodoFacts(todo));
    if (!current.valid || current.note?.source_session !== session) return null;
    original = current.note.work_summary;
  } else if (typeof original === "string" && original.trimStart().startsWith("{")) {
    // Preserve opaque, malformed and stale structured records for manual review.
    return null;
  }
  if (original != null && original !== "") {
    if (context.work_summary !== undefined && context.work_summary !== original) return null;
    context.work_summary = original;
  }
  if (typeof context.work_summary !== "string") return null;
  validateRawContext(context);
  return context;
}

/** Workbench reviews the recorded outputs in the original managed checkout.
 * Only the count and readiness leave Core. Explicit CLI inputs stay separate. */
async function recordedOutputs(workspace: string, note: JsonObject) {
  const outputs = new Set<string>();
  for (const file of (note.files_touched ?? []) as JsonObject[]) {
    if (file.action === "deleted") outputs.delete(String(file.path));
    if (file.action === "created" || file.action === "edited") outputs.add(String(file.path));
  }
  const count = outputs.size;
  try {
    const root = await realpath(workspace);
    for (const name of outputs) {
      const path = resolve(root, name);
      const local = relative(root, path);
      if (isAbsolute(name) || isAbsolute(local) || local.split(/[\\/]/u).includes("..") ||
          await realpath(path) !== path || !(await stat(path)).isFile()) return {count, ready: false};
    }
    return {count, ready: true};
  } catch {
    return {count, ready: false};
  }
}

/** A ready session owns no running execution. Obtain a new sender preparation
 * at the reviewed head, then move the claim and lease at exactly that commit.
 * An interrupted transfer can recover only its own preparation receipt. */
async function transferIdleTodo(store: AuthorityStore, input: JsonObject, goalId: string, todoId: string,
  owner: string, target: string | null, session: string, registered: string[], observeWorkspace?: ClaimWorkspaceObserver) {
  const fields = new Set([...requestFields, "registry_source", "expected_registry_sha256"]);
  if (input.review_outputs === true) fields.add("review_outputs");
  if (!target || target === owner || Object.keys(input).some(key => !fields.has(key))) {
    return reject("invalid_continuation_request", "Select a different receiver for a prepared idle task without supplying execution proof");
  }
  const revision = requireAuthorityStoreId(input.expected_provider_revision, "reviewed revision");
  const operation = requireAuthorityStoreId(input.operation_id, "operation id");
  const registry = requireReviewedRegistrySha256(input.expected_registry_sha256);
  const sourceCurrent = registryAuthoritySourceCheck(input, true, registry);
  const workspace = requireAuthorityStoreId(input.workspace, "workspace");
  const artifacts = input.artifacts ?? [];
  const scope = {goal_id: goalId, todo_id: todoId};
  const request = canonicalAuthoritySha256({...scope, owner, target, session, operation, revision, registry, workspace, artifacts,
    ...(input.review_outputs === true ? {review_outputs: true} : {})});
  const preparation = "handoff-source:" + request;
  const execution = {...scope, actor_agent_id: owner, registered_agents: registered};
  const currentInputs = async (head: JsonObject) => {
    if (!(await availability(workspace, artifacts, null)).ready) return false;
    if (input.review_outputs === true) {
      const todo = indexCoordinationProjection(head, goalId).todos.get(todoId)!;
      const note = validateContinuationNote(todo.note, computeContinuationTodoFacts(todo));
      if (!note.valid || !note.note || !(await recordedOutputs(workspace, note.note)).ready) return false;
    }
    return sourceCurrent();
  };
  const inspectSource = (head: JsonObject) => {
    const index = indexCoordinationProjection(head, goalId);
    const todo = index.todos.get(todoId);
    const plan = planLeaseClaimTransfer({requested: true, handoff_mode: String(head.handoff_mode),
      todo, owner, new_owner: target, registered_agents: registered, updated_at: new Date().toISOString()});
    if (plan.status === "rejected") return reject(plan.code, "Review the selected task and its proposed receiver");
    const note = todo && validateContinuationNote(todo.note, computeContinuationTodoFacts(todo));
    if (!note?.valid || note.note?.source_session !== session) {
      return reject("continuation_not_ready", "Use the original session and a current, explicitly prepared handoff note");
    }
    return null;
  };
  const sender = {...execution, operation_id: preparation, expected_role: "agent", claimed_by: owner,
    expected_provider_revision: revision, manage_execution: true, dry_run: false, now: new Date()};
  let receipt = await store.readReceipt(preparation);
  if (receipt.status === "missing") {
    const head = await store.loadAuthority();
    if (head.status !== "loaded") return {ok: false, ...head};
    if (head.provider_revision !== revision) return reject("provider_revision_mismatch", "Review the task again before transferring");
    const refusal = inspectSource(head.head);
    if (refusal) return refusal;
    const lease = indexCoordinationProjection(head.head, goalId).leases.get(todoId);
    if (lease && leaseIsActive(canonicalTaskLease(lease, goalId, todoId), new Date())) {
      return reject("todo_lease_conflict", "An execution still holds the task. Wait for it to finish or use its authorized transfer");
    }
    if (!await currentInputs(head.head)) return reject("continuation_not_ready", "Restore required inputs and check the original registration");
    const claimed = await executeCoordinationTodoClaim(store, {...sender, required_handoff_mode: "hard_lease",
      now: new Date()}, sourceCurrent, observeWorkspace);
    receipt = await store.readReceipt(preparation);
    if (!accepted.has(String(claimed.status))) return {
      ...reject(String(claimed.reason_code ?? "continuation_not_ready"),
        "Sender execution could not be confirmed. Inspect the task before retrying the original request"),
      ...(receipt.status === "found" ? {sender_prepared: true} : {}),
    };
  }
  // Reconstruct the original request even after ownership moved. Only the
  // lifecycle owner's receipt check can replay it. A new write still needs
  // live execution, current inputs and an unchanged source revision below.
  if (receipt.status !== "found" || receipt.receipts.length !== 1) {
    return reject("continuation_not_ready", "Sender preparation unavailable. Retry the same request");
  }
  const original = receipt.receipts[0];
  const claim = canonicalAuthorityObject(original.result, "sender claim");
  const lease = canonicalTaskLease(canonicalAuthorityObject(claim.lease, "sender execution"), goalId, todoId);
  if (original.schema_version !== COORDINATION_TODO_CLAIM_RECEIPT_SCHEMA || original.goal_id !== goalId ||
      original.request_sha256 !== canonicalAuthoritySha256(todoClaimRequestIdentity(sender)) ||
      original.operation_id !== preparation || claim.claim_operation_id !== preparation || claim.todo_id !== todoId ||
      claim.claimed_by !== owner || claim.execution_managed !== true || claim.todo_changed !== false ||
      claim.lease_changed !== true || lease.owner !== owner ||
      lease.idempotency_key !== claimExecutionKey(goalId, todoId, owner, preparation)) {
    return reject("claim_execution_unavailable", "The original sender execution could not be verified");
  }
  const moved = await executeCanonicalTaskLeaseLifecycle(store, {...scope, operation: "transfer", transfer_claim: true,
    owner, idempotency_key: String(lease.idempotency_key), expected_version: leaseVersion(lease),
    new_owner: target, new_idempotency_key: claimExecutionKey(goalId, todoId, target, "handoff-receiver:" + request),
    expected_provider_revision: receipt.provider_revision, required_handoff_mode: "hard_lease",
    ttl_seconds: DEFAULT_TASK_LEASE_TTL_SECONDS, registered_agents: registered, now: new Date()}, async () => {
      const current = await store.loadAuthority();
      if (current.status !== "loaded" || current.provider_revision !== receipt.provider_revision || inspectSource(current.head)) {
        throw new Error("Review the changed task before transferring");
      }
      await claimExecutionProof(store, current.head, {...execution, now: new Date()}, preparation, observeWorkspace);
      if (!await currentInputs(current.head)) throw new Error("Restore required inputs and check the original registration");
    });
  if (!accepted.has(String(moved.status))) return {...reject(String(moved.reason_code ?? moved.conflict_kind ?? "continuation_not_ready"),
    "Sender preparation was recorded. Inspect current ownership and retry only the original request"), sender_prepared: true};
  return {ok: true, action: "transfer", ...scope, agent_id: owner, target_agent_id: target,
    provider_revision: moved.provider_revision, result: {operation_id: moved.operation_id, status: moved.status,
      transferred: true, claimed_by: moved.claimed_by}};
}

export async function executeTodoContinuation(store: AuthorityStore, value: unknown,
  observeWorkspace?: ClaimWorkspaceObserver): Promise<JsonObject> {
  const input = canonicalAuthorityObject(value, "continuation request");
  const goalId = requireAuthorityStoreId(input.goal_id, "goal id");
  // A session switch never selects work. Count the owner's open claims at
  // the exact revision we inspect; status pages can be stale or truncated.
  const claims = input.inspect_claims === true;
  if (input.inspect_claims !== undefined && (!claims || input.action !== "inspect"
      || input.todo_id !== undefined || input.lease_proof !== undefined || input.target_agent_id !== undefined)) {
    return reject("invalid_continuation_request", "Claim summaries are read-only and take no Task or execution proof");
  }
  const drafting = input.draft !== undefined || input.draft_id !== undefined;
  const idle = input.idle === true;
  if (input.idle !== undefined && (!idle || !drafting || input.lease_proof !== undefined)) {
    return reject("invalid_continuation_request", "Use idle only with a reviewed draft and no execution proof");
  }
  if (drafting && (claims || input.target_agent_id != null ||
      !(input.action === "inspect" && input.draft === true && input.draft_id === undefined ||
        input.action === "prepare" && input.draft === undefined && typeof input.draft_id === "string") ||
      Object.keys(input).some(k => !requestFields.includes(k) &&
        !["draft", "draft_id", "lease_proof", "context"].includes(k) &&
        !(idle && ["idle", "registry_source", "expected_registry_sha256"].includes(k))))) {
    return reject("invalid_continuation_request", "Review or confirm one current owner draft without a receiver");
  }
  const selected = claims ? null : requireAuthorityStoreId(input.todo_id, "Todo id");
  const agentId = requireAuthorityStoreId(input.agent_id, "agent id");
  const sessionId = bounded(input.session_id, "session id", 160);
  if (input.action !== "prepare" && input.action !== "inspect" && input.action !== "adopt" && input.action !== "transfer") {
    throw new Error("invalid continuation action");
  }
  if (!Array.isArray(input.registered_agents) || !input.registered_agents.includes(agentId)) {
    return reject("actor_not_registered", "Use the registered lane bound to this host session");
  }
  const registered = input.registered_agents.map(v => requireAuthorityStoreId(v, "registered agent"));
  const targetAgentId = input.target_agent_id != null
    ? requireAuthorityStoreId(input.target_agent_id, "target agent id") : null;
  if (targetAgentId != null && !registered.includes(targetAgentId)) {
    return reject("target_agent_not_registered", "Target agent must be registered for this goal");
  }
  if (input.action === "transfer" && selected !== null) {
    return transferIdleTodo(store, input, goalId, selected, agentId, targetAgentId, sessionId, registered, observeWorkspace);
  }
  const proof = decodeTaskLeaseProof(input.lease_proof);
  const head = await store.loadAuthority();
  if (head.status !== "loaded") return {ok: false, ...head};
  // A read pinned to a reviewed task must not silently inspect a newer
  // version. Writes have their own receipt recovery before checking CAS.
  if (input.action === "inspect" && input.expected_provider_revision != null &&
      input.expected_provider_revision !== head.provider_revision) {
    return reject("provider_revision_mismatch", "Refresh the selected task before inspecting the handoff");
  }
  validateCoordinationTodoReadModel(head.head, goalId);
  const projection = indexCoordinationProjection(head.head, goalId);
  let todoId = selected;
  if (todoId === null) {
    let count = 0;
    for (const [id, row] of projection.todos) {
      if (row.role !== "agent" || row.archive_state !== "active" || row.status !== "open" || row.claimed_by !== agentId) continue;
      count++;
      todoId = id;
    }
    if (count !== 1 || todoId === null) return {ok: true, goal_id: goalId, agent_id: agentId,
      provider_revision: head.provider_revision, claimed_count: count, preview: null};
  }
  const todo = projection.todos.get(todoId);
  if (!todo) return reject("todo_not_found", "The stable Todo ID no longer exists; do not recreate it from text");
  if (todo.status !== "open" || todo.archive_state !== "active") return reject("todo_not_open", "Todo is no longer open and active");
  if (input.action === "inspect" && targetAgentId !== null) {
    // Reuse the exact claim planner without applying its proposed mutation.
    // This checks the pairing only. It neither supplies nor grants a lease.
    const plan = planLeaseClaimTransfer({requested: true,
      handoff_mode: typeof head.head.handoff_mode === "string" ? head.head.handoff_mode : "legacy",
      todo, owner: agentId, new_owner: targetAgentId, registered_agents: registered, updated_at: new Date().toISOString()});
    if (plan.status === "rejected") return reject(plan.code, "Review the selected task and its proposed receiver");
    if (plan.status !== "transfer") return reject("invalid_continuation_request", "Select a different receiver");
  }
  const leased = ![undefined, "legacy", "soft_claim"].includes(head.head.handoff_mode as string | undefined)
    || projection.leases.has(todoId);
  const authorityInput = {goal_id: goalId, todo_id: todoId, agent_id: agentId,
    registered_agents: registered, proof};
  const execution = leased ? continuationExecutionAuthority(head.head, authorityInput)
    : {allowed: true, reason_code: "lease_not_required"};
  const common = {goal_id: goalId, todo_id: todoId, expected_role: "agent",
    actor_agent_id: agentId, registered_agents: registered, dry_run: false, now: new Date()};
  if (input.action === "prepare" || drafting) {
    if (todo.claimed_by !== agentId) return reject("continuation_owner_required", "Only the current Todo owner can prepare a continuation note");
    // A leased handoff requires execution authority. Ordinary note-edit admission
    // cannot replace this check; the update below pins the same source CAS.
    if (idle && (head.head.handoff_mode !== "hard_lease" || todo.role !== "agent" || !observeWorkspace)) {
      return reject("continuation_not_ready", "Idle preparation requires a local hard-lease Agent task");
    }
    const retained = projection.leases.get(todoId);
    if (idle && retained && leaseIsActive(canonicalTaskLease(retained, goalId, todoId), common.now)) {
      return reject("todo_lease_conflict", "An execution holds the task. Wait for it to finish");
    }
    if (!idle && leased && !execution.allowed) return reject(execution.reason_code,
      "Preparation requires the current execution lease and admission; inspect the reported authority gap");
    let context: ContinuationNoteContext;
    if (drafting) {
      const revision = input.action === "inspect" ? head.provider_revision :
        requireAuthorityStoreId(input.expected_provider_revision, "reviewed revision");
      const replay = revision !== head.provider_revision;
      let draft: ReturnType<typeof draftContext>;
      try {
        draft = draftContext(todo, input.context, replay, sessionId);
      } catch {
        return reject("invalid_continuation_request", "Review the context fields and limits. The original note must fit in 2000 UTF-16 units.");
      }
      if (!draft) return reject("continuation_not_ready",
        "Review the current plain note. Supply work_summary if absent. Keep existing or stale handoff records separate.");
      const workspace = requireAuthorityStoreId(input.workspace, "workspace");
      const artifacts = input.artifacts ?? [];
      const inputs = await availability(workspace, artifacts, retained?.write_workspace);
      const outputs = await recordedOutputs(workspace, draft);
      if (!inputs.ready || inputs.workspace_matches === false || !outputs.ready) return reject("continuation_not_ready",
        "Restore the original workspace and required inputs and outputs before reviewing or preparing.");
      const registry = idle ? requireReviewedRegistrySha256(input.expected_registry_sha256) : null;
      const checkout = idle && observeWorkspace && todo.task_domain === "code" && todo.task_repository
        ? await observeWorkspace() : null;
      const id = canonicalAuthoritySha256({goalId, todoId, agentId, sessionId, revision, workspace,
        ...(idle ? {registry, source: input.registry_source, registered, checkout} : {}),
        artifacts, proof, context: draft});
      const inspect = input.action === "inspect";
      if (!inspect && input.draft_id !== id) return reject("continuation_not_ready", "Review the changed draft before preparing");
      const scope = {goal_id: goalId, todo_id: todoId, agent_id: agentId};
      const preview = {ok: true, action: "inspect", ...scope, provider_revision: revision,
        ...(inspect ? evidenceReview(todo, "prepare_if_agreed") : {}),
        draft: {id, context: draft, failed_attempt_count: failedAttempts(draft), recorded_outputs: outputs}};
      if (registry !== null && observeWorkspace) {
        const sourceCurrent = registryAuthoritySourceCheck(input, true, registry);
        const ready = async () => await sourceCurrent() &&
          (await availability(workspace, artifacts, null)).ready && (await recordedOutputs(workspace, draft)).ready;
        const checkWorkspace: ClaimWorkspaceObserver = async scopes => {
          const current = await observeWorkspace(scopes);
          if (!sameLeaseWorkspace(current, checkout)) throw new Error("Reviewed worktree changed");
          return current;
        };
        const operation = inspect ? "handoff-preview:" + id : requireAuthorityStoreId(input.operation_id, "operation id");
        const note = JSON.stringify(buildContinuationNote(draft, sessionId, computeContinuationTodoFacts(todo)));
        const result = await executeCoordinationTodoUpdate(store, {...common, now: new Date(), dry_run: inspect,
          operation_id: operation, expected_provider_revision: revision, expected_registry_sha256: registry,
          continuation_draft_id: id, idle_continuation: true, patch: {note}, clear_fields: []}, ready, checkWorkspace);
        // The underlying update diagnostics can include lease keys. Expose
        // only the selected note on preview and a bounded receipt on save.
        if (!inspect && result.status === "ambiguous") {
          return {ok: false, status: result.status, reason_code: result.reason_code,
            reason: "Save may have committed. Retry the identical request with the original operation id.",
            recovery: {operation_id: operation, retry_with_same_operation_id: true}};
        }
        if (inspect ? result.status !== "planned" : !accepted.has(String(result.status))) {
          return reject(String(result.reason_code ?? result.conflict_kind ?? "continuation_not_ready"),
            "Check current ownership, registration, execution and files before reviewing the task again");
        }
        if (inspect) return preview;
        const current = await store.loadAuthority();
        const index = current.status === "loaded" ? indexCoordinationProjection(current.head, goalId) : null;
        const saved = index?.todos.get(todoId);
        const lease = index?.leases.get(todoId);
        const verified = current.status === "loaded" && current.head.handoff_mode === "hard_lease" &&
          current.provider_revision === result.provider_revision && saved?.claimed_by === agentId && saved.note === note &&
          validateContinuationNote(note, computeContinuationTodoFacts(saved)).valid &&
          lease?.status === "released" && lease.owner === agentId &&
          lease.idempotency_key === claimExecutionKey(goalId, todoId, agentId, idleDraftOperation(id)) &&
          await matchesObservedLeaseWorkspace(checkout, observeWorkspace) && await ready();
        return {ok: verified, action: "prepare", ...scope, result: {operation_id: operation, status: result.status},
          note_readback_verified: verified, provider_revision: current.status === "loaded" ? current.provider_revision : null,
          ...(!verified ? {reason_code: "continuation_not_ready",
            reason: "Save recorded. Inspect the current note and execution before transferring."} : {})};
      }
      if (inspect) return preview;
      context = draft;
    } else {
      context = buildContextFromInput(input);
      const artifacts = input.artifacts ?? [];
      if (input.workspace !== undefined || !Array.isArray(artifacts) || artifacts.length) {
        const inputs = await availability(input.workspace, artifacts, null);
        if (!inputs.ready) return reject("continuation_not_ready",
          "Restore the workspace or required artifacts and inspect the Todo before retrying the same operation.");
      }
    }
    const todoFacts = computeContinuationTodoFacts(todo);
    const noteObj = buildContinuationNote(context, sessionId, todoFacts);
    const note = JSON.stringify(noteObj);
    const result = await executeCoordinationTodoUpdate(store, {...common,
      operation_id: requireAuthorityStoreId(input.operation_id, "operation id"),
      expected_provider_revision: requireAuthorityStoreId(input.expected_provider_revision, "expected revision"),
      patch: {note}, clear_fields: [],
      ...(drafting ? {continuation_draft_id: String(input.draft_id)} : {}),
      lease_idempotency_key: proof?.idempotency_key, lease_expected_version: proof?.expected_version});
    const current = await store.loadAuthority();
    // Adoption can advance the revision before a lost prepare reply is
    // retried. Keep its original receipt, but verify the owner-bound facts
    // and execution authority again even when the note bytes still match.
    const committed = accepted.has(String(result.status));
    const saved = current.status === "loaded" ? indexCoordinationProjection(current.head, goalId).todos.get(todoId) : undefined;
    const verified = committed && current.status === "loaded" && saved?.note === note &&
      computeContinuationTodoFacts(saved) === todoFacts &&
      (!leased || continuationExecutionAuthority(current.head, authorityInput).allowed);
    return {ok: verified, action: "prepare", result,
      ...(committed && !verified ? {reason_code: "continuation_not_ready",
        reason: "Preparation was recorded but current authority or context could not be verified. Inspect before transferring."} : {}),
      note_readback_verified: verified, goal_id: goalId, todo_id: todoId,
      provider_revision: current.status === "loaded" ? current.provider_revision : null};
  }
  const owner = todo.claimed_by === agentId;
  const environment = await availability(input.workspace, input.artifacts ?? [],
    owner && proof && execution.allowed ? projection.leases.get(todoId)?.write_workspace : null);
  const noteValidation: ContinuationNoteValidation = validateContinuationNote(todo.note, computeContinuationTodoFacts(todo));
  const validNote = noteValidation.valid;
  const note = noteValidation.note;
  // Build a digest-friendly summary. The CLI can render this as a readable
  // handoff context for the target agent.
  const digest: ContinuationNoteContext | undefined = validNote ? {
    work_summary: typeof note!.work_summary === "string" ? note!.work_summary : undefined,
    rationale: typeof note!.rationale === "string" ? note!.rationale : undefined,
    approaches_tried: Array.isArray(note!.approaches_tried) ? note!.approaches_tried : undefined,
    next_steps: Array.isArray(note!.next_steps) ? note!.next_steps : undefined,
    files_touched: Array.isArray(note!.files_touched) ? note!.files_touched : undefined,
    key_decisions: Array.isArray(note!.key_decisions) ? note!.key_decisions : undefined,
    open_questions: Array.isArray(note!.open_questions) ? note!.open_questions : undefined,
    source_refs: Array.isArray(note!.source_refs) ? note!.source_refs : undefined,
  } : undefined;
  const otherTarget = targetAgentId !== null && targetAgentId !== agentId;
  // Keep inspection and adoption on the same predicates. A missing note is
  // normal for the current owner before any handoff has been agreed.
  const sameSession = validNote && note!.source_session === sessionId;
  const canAdopt = validNote && environment.ready === true && !sameSession &&
    (!leased || (execution.allowed && !otherTarget));
  // The selected pair already passed planLeaseClaimTransfer. A prepared idle
  // sender cannot execute now, but transferIdleTodo can acquire execution.
  // Check the same head without claiming or forwarding the proposed lease.
  let outputs;
  let idleAction: InspectionAction | undefined;
  if (input.action === "inspect" && otherTarget && sameSession && note && environment.workspace_available &&
      !proof && execution.reason_code === "handoff_mode_requires_lease" && observeWorkspace &&
      !goalObjectiveWorkGuard(head.head, agentId) && !todoExecutionDependencyRejection(projection.todos, todoId, common.now)) {
    const lease = projection.leases.get(todoId);
    if (!lease || !leaseIsActive(canonicalTaskLease(lease, goalId, todoId), common.now)) {
      const plan = await prepareClaimExecution(head.head, {...common, claimed_by: agentId,
        operation_id: "handoff-preview"}, observeWorkspace).catch(() => null);
      if (plan && "lease" in plan) {
        // An explicit artifact can disappear without a change to the task or lease.
        if (!environment.ready) idleAction = "restore_inputs";
        else {
          if (input.review_outputs === true) outputs = await recordedOutputs(String(input.workspace), note);
          if (!outputs || outputs.ready) idleAction = "review_transfer";
        }
      }
    }
  }
  // Keep localized displays independent of both recovery prose and task text.
  // These are inspection hints only. Writes still validate the current head.
  const inspectionStep = (): [InspectionAction, unknown] => {
    if (idleAction) return [idleAction, null]; // Targeted previews expose the action only.
    if (canAdopt && environment.workspace_matches === false) {
      return ["resolve_execution", `You can adopt the context here. ${LEASE_WORKSPACE_DIVERGENCE.reason}`];
    }
    if (canAdopt) return ["review_adoption", todo.text];
    if (leased && !execution.allowed) {
      if (owner && execution.reason_code === "lease_fence_required") {
        return ["inspect_with_proof", "Repeat handoff inspect with your current --task-lease-idempotency-key and --task-lease-expected-version."];
      }
      if (owner && sameSession && execution.reason_code === "handoff_mode_requires_lease") {
        return ["resolve_execution", "Execution is blocked. Review reassignment with handoff inspect --target-agent-id. Transfer requires authorization."];
      }
      return ["resolve_execution", "Resolve execution_authority first. Changing owners requires an authorized task-lease transfer --transfer-claim."];
    }
    if (!environment.ready) return ["restore_inputs", "Restore the missing workspace or artifacts and repeat handoff inspect."];
    if (leased && otherTarget) return ["review_transfer",
      "An owner change requires authorized task-lease transfer --transfer-claim. The receiver inspects with its own proof."];
    if (sameSession) return ["inspect_from_receiver",
      "The source session cannot adopt its own note. Have the receiving session run handoff inspect."];
    return owner
      ? ["prepare_if_agreed", note?.kind === CONTINUATION_NOTE_MARKER
        ? "Review the existing record before using handoff prepare to replace it."
        : "Review the original note with handoff inspect --draft. Confirm an agreed handoff with handoff prepare --draft-id."]
      : ["request_note", "Ask the current owner to use handoff prepare for an agreed handoff, then repeat handoff inspect."];
  };
  const [nextAction, nextStep] = inspectionStep();
  const facts = {goal_id: goalId, todo_id: todoId, provider_revision: head.provider_revision,
    note_state: validNote ? "current" : note?.kind === CONTINUATION_NOTE_MARKER ? "stale" : "missing",
    can_adopt: canAdopt};
  const packet: JsonObject = {ok: true, action: "inspect", ...facts, todo_status: todo.status, claimed_by: todo.claimed_by,
    availability: environment, decision_rationale: validNote ? note!.rationale : null,
    evidence_refs: [`todo:${todoId}`, `revision:${head.provider_revision}`, ...(validNote && Array.isArray(note!.source_refs) ? note!.source_refs as string[] : [])],
    next_step: nextStep,
    ...(leased ? {execution_authority: execution} : {}),
    digest};
  if (input.action === "inspect") {
    // Forward only the allowlisted preview to an authorized display. A missing
    // or stale account of earlier attempts cannot establish zero failures.
    const preview = {...facts, ...(outputs ? {recorded_outputs: outputs} : {}), agent_id: agentId, claimed_by: todo.claimed_by ?? null,
      source_session_matches: validNote ? sameSession : null,
      execution_authority: leased ? {allowed: execution.allowed, reason_code: execution.reason_code} : null,
      workspace_available: environment.workspace_available, artifact_count: environment.artifacts.length,
      ...(environment.workspace_matches === undefined ? {} : {workspace_matches: environment.workspace_matches}),
      missing_artifact_count: environment.artifacts.filter(row => !row.available).length,
      failed_attempt_count: failedAttempts(digest),
      next_action: nextAction};
    if (claims || targetAgentId !== null) return {ok: true, goal_id: goalId, agent_id: agentId,
      provider_revision: head.provider_revision, ...(claims ? {claimed_count: 1} : {target_agent_id: targetAgentId}), preview};
    return {...packet, preview, ...(owner ? evidenceReview(todo, nextAction) : {})};
  }
  if (leased && (!owner || otherTarget)) {
    return {...packet, ...reject("continuation_transfer_required",
      "The source must use task-lease transfer --transfer-claim; the receiver then adopts with its own current lease proof")};
  }
  if (leased && !execution.allowed) return {...packet, ...reject(execution.reason_code,
    "Adoption requires the current execution lease and admission; inspect the reported authority gap")};
  if (!canAdopt) return {...packet, ...reject("continuation_not_ready", "Inspect and repair the reported note/session/availability gap before adopting")};
  const adoptOwnerId = targetAgentId ?? agentId;
  const preClaimFacts = stableFacts(todo);
  // Construct a handoff transfer grant binding source owner, target owner,
  // todo id, exact revision, and current continuation-note fingerprint. The
  // note fingerprint is computed by the shared validateContinuationNote so the
  // final claim authority reuses the exact same canonicalization. An invalid
  // note yields empty noteFacts, which the final decision will reject.
  const transferGrant = adoptOwnerId !== todo.claimed_by ? {
    schema_version: "todo_transfer_grant_v0" as const,
    source_agent_id: todo.claimed_by as string,
    target_agent_id: adoptOwnerId,
    todo_id: todoId,
    expected_revision: requireAuthorityStoreId(input.expected_provider_revision, "expected revision"),
    continuation_note_facts: noteValidation.noteFacts,
  } : undefined;
  const result = leased
    ? await sealLeasedContinuationAdoption(store, {...authorityInput, session_id: sessionId,
        operation_id: requireAuthorityStoreId(input.operation_id, "operation id"),
        expected_provider_revision: requireAuthorityStoreId(input.expected_provider_revision, "expected revision"),
        note_facts: noteValidation.noteFacts})
    : await executeCoordinationTodoClaim(store, {...common, claimed_by: adoptOwnerId,
    operation_id: requireAuthorityStoreId(input.operation_id, "operation id"),
    expected_provider_revision: requireAuthorityStoreId(input.expected_provider_revision, "expected revision"),
    transfer_grant: transferGrant});
  // Historical receipt replay alone never proves current authority.
  const current = await store.loadAuthority();
  const currentTodo = current.status === "loaded" ? indexCoordinationProjection(current.head, goalId).todos.get(todoId) : undefined;
  const verified = currentTodo?.status === "open" && currentTodo.archive_state === "active" &&
    currentTodo.claimed_by === adoptOwnerId && currentTodo.note === todo.note && stableFacts(currentTodo) === preClaimFacts &&
    current.status === "loaded" && current.provider_revision === result.provider_revision &&
    (!leased || continuationExecutionAuthority(current.head, authorityInput).allowed);
  return {...packet, action: "adopt", ok: accepted.has(String(result.status)) && verified,
    ...(leased ? {adoption: result} : {claim: result}), current_authority_verified: verified, target_agent_id: adoptOwnerId,
    provider_revision: current.status === "loaded" ? current.provider_revision : null};
}
