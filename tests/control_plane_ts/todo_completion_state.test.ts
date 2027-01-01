import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

import { EffectRuntimeRequestError } from "../../loopx/control_plane/effect_runtime_errors.ts";
import { FileAuthorityStore } from "../../loopx/control_plane/coordination/file_authority_store.ts";
import { SqliteAuthorityStore } from "../../loopx/control_plane/coordination/sqlite_authority_store.ts";
import { closeAllSqliteAuthorityHandles } from "../../loopx/control_plane/coordination/sqlite_authority_pool.ts";
import { coordinationTodoReadModel } from "../../loopx/control_plane/coordination/coordination_projection.ts";
import { TODO_CANONICAL_READ_RECORD_SCHEMA } from "../../loopx/control_plane/coordination/coordination_state_contract.ts";
import {
  completionTurnOperationId, executeCoordinationTodoTerminalLifecycle as execute,
  type CoordinationTodoTerminalLifecycleInput,
} from "../../loopx/control_plane/coordination/todo_terminal_lifecycle.ts";
import { localTodoCompletionIdentity } from "../../loopx/control_plane/todos/completion_fence.ts";
import {
  buildTodoCompletionMetadataUpdates,
  classifyTodoCompletionState,
  type TodoCompletionStateObservation,
  normalizeTodoNoFollowup,
  normalizeTodoCompletionContinuation,
  normalizeTodoCompletionRecovery,
  requireTodoCompletionMetadata,
  selectTodoCompletionState,
  TODO_COMPLETION_STATE_REQUEST_SCHEMA,
} from "../../loopx/control_plane/todos/completion_state.ts";
import {
  createEffectRuntimeHandlers,
  dispatchEffectRuntimeMethod,
} from "../../loopx/control_plane/effect_runtime_handlers.ts";

const fixture = JSON.parse(
  readFileSync(
    new URL(
      "../fixtures/control_plane/todo_completion_state_characterization_v0.json",
      import.meta.url,
    ),
    "utf8",
  ),
) as {
  schema_version: string;
  source_baseline: string;
  cases: Array<{
    name: string;
    method: "normalize" | "require_metadata" |
      "evaluate" | "metadata_updates";
    request: Record<string, unknown>;
    expected_result?: Record<string, unknown>;
    expected_error?: string;
  }>;
};

function normalizeValue(request: Record<string, unknown>) {
  const value = request.kind === "no_followup" ? normalizeTodoNoFollowup(request.value) :
    request.kind === "continuation" ? normalizeTodoCompletionContinuation(request.value) : normalizeTodoCompletionRecovery(request.value);
  return {schema_version: "loopx_todo_completion_state_result_v0", kind: request.kind, value};
}
function requireValue(request: Record<string, unknown>) {
  return {schema_version: "loopx_todo_completion_state_result_v0", value: requireTodoCompletionMetadata(String(request.key), request.value)};
}
const methods = {
  normalize: normalizeValue,
  require_metadata: requireValue,
  evaluate: selectTodoCompletionState,
  metadata_updates: buildTodoCompletionMetadataUpdates,
} as const;

test("persisted completion spellings and lifecycle compatibility remain exact", () => {
  assert.equal(
    fixture.schema_version,
    "loopx_todo_completion_state_characterization_v0",
  );
  assert.equal(fixture.source_baseline, "0c59d47f6");
  assert.equal(fixture.cases.length, 10);
  for (const item of fixture.cases) {
    const evaluate = methods[item.method];
    if (item.expected_error) {
      assert.throws(
        () => evaluate(item.request),
        (error: unknown) =>
          error instanceof Error && error.message === item.expected_error,
        item.name,
      );
    } else {
      assert.deepEqual(evaluate(item.request), item.expected_result, item.name);
    }
  }
});

test("whole completion owner selects continuation and rejects contradictory intent", () => {
  const request = {
    schema_version: TODO_COMPLETION_STATE_REQUEST_SCHEMA,
    todo: { status: "open", no_followup: false },
  };
  for (const [noFollowup, hasSuccessor, continuation] of [
    [false, false, "active_goal"],
    [false, true, "successor"],
    [true, false, "no_followup"],
  ] as const) {
    assert.deepEqual(selectTodoCompletionState({
      ...request, requested_no_followup: noFollowup, has_successor: hasSuccessor,
    }), {
      schema_version: "loopx_todo_completion_state_result_v0",
      continuation, recovery: null,
    });
  }
  assert.throws(() => selectTodoCompletionState({
    ...request, requested_no_followup: true, has_successor: true,
  }), /cannot record both no_followup and a successor/);
});

test("retired scalar and summary RPCs fail closed", async () => {
  const handlers = createEffectRuntimeHandlers({fingerprint: "completion-retirement-test", requestShutdown: () => undefined});
  for (const method of ["todo.completion_state.continuation_for_write", "todo.completion_state.normalize",
    "todo.completion_state.require_metadata", "todo.summary.project"]) {
    await assert.rejects(dispatchEffectRuntimeMethod(handlers, method, {}), /unsupported Effect runtime method/);
  }
});

test("runtime boundary rejects malformed authority input", () => {
  const valid = {
    schema_version: TODO_COMPLETION_STATE_REQUEST_SCHEMA,
    todo: {
      status: "open",
      no_followup: false,
      completion_continuation: "",
    },
    requested_no_followup: false,
    has_successor: false,
  };
  assert.throws(
    () => selectTodoCompletionState({ ...valid, schema_version: "v1" }),
    /schema mismatch/,
  );
  assert.throws(
    () => selectTodoCompletionState({ ...valid, requested_no_followup: "false" }),
    /requested_no_followup must be a boolean/,
  );
  assert.throws(
    () => buildTodoCompletionMetadataUpdates({
      schema_version: TODO_COMPLETION_STATE_REQUEST_SCHEMA,
      block: { successor_todo_ids: [42] },
      target_status: "done",
      normalized_status: "done",
      completion_continuation: null,
      completion_recovery: null,
      no_followup: null,
      successor_todo_ids: null,
    }),
    /array of strings/,
  );
});

test("state and metadata decisions do not mutate caller input", () => {
  const request = fixture.cases.find((item) => item.method === "evaluate")!.request;
  const before = structuredClone(request);
  selectTodoCompletionState(request);
  assert.deepEqual(request, before);

  const metadata = fixture.cases.find(
    (item) => item.method === "metadata_updates",
  )!.request;
  const metadataBefore = structuredClone(metadata);
  buildTodoCompletionMetadataUpdates(metadata);
  assert.deepEqual(metadata, metadataBefore);
});

test("lifecycle reentry emits a distinct terminal recovery", () => {
  assert.deepEqual(
    selectTodoCompletionState({
      schema_version: TODO_COMPLETION_STATE_REQUEST_SCHEMA,
      todo: {
        status: "done",
        no_followup: false,
        completion_continuation: "active_goal",
      },
      requested_no_followup: true,
      has_successor: false,
      completion_identity_source: "lifecycle_reentry",
    }),
    {
      schema_version: "loopx_todo_completion_state_result_v0",
      continuation: "no_followup",
      recovery: "lifecycle_reentry_terminal_closeout",
    },
  );
});

const schema_version = TODO_COMPLETION_STATE_REQUEST_SCHEMA;
const active = {status: "done", no_followup: false, completion_continuation: "active_goal"};
const closeout = {schema_version, todo: active, requested_no_followup: true, has_successor: false};

test("status normalization retains recovery and rejects malformed states", () => {
  for (const status of ["DONE", " done "]) {
    const request = {...closeout, todo: {...active, status}};
    assert.equal(selectTodoCompletionState(request).recovery, "same_turn_terminal_closeout");
    assert.equal(selectTodoCompletionState({...request, completion_identity_source: "lifecycle_reentry"}).recovery,
      "lifecycle_reentry_terminal_closeout");
  }
  for (const status of [undefined, null, "", "unknown", 1, ["done"]]) {
    assert.throws(() => selectTodoCompletionState({...closeout, todo: {...active, status}}), EffectRuntimeRequestError);
  }
});

test("done flags must agree with typed continuations but allow legacy repair", () => {
  for (const completion_continuation of ["active_goal", "successor", "no_followup"]) {
    const todo = {...active, completion_continuation, no_followup: completion_continuation !== "no_followup"};
    assert.throws(() => selectTodoCompletionState({...closeout, todo}), EffectRuntimeRequestError);
  }
  const todo = {...active, completion_continuation: null, no_followup: true};
  assert.deepEqual(selectTodoCompletionState({...closeout, todo, requested_no_followup: false}),
    {schema_version: "loopx_todo_completion_state_result_v0", continuation: "no_followup", recovery: null});
});

test("lifecycle identity only authorizes closing a completed active goal", () => {
  for (const change of [{requested_no_followup: false}, {has_successor: true}, {todo: {...active, status: "open"}},
    {todo: {...active, completion_continuation: null}}, {todo: {...active, no_followup: true}},
    {todo: {...active, completion_continuation: "successor"}}]) {
    assert.throws(() => selectTodoCompletionState({...closeout, ...change,
      completion_identity_source: "lifecycle_reentry"}), EffectRuntimeRequestError);
  }
});

const metadata = {schema_version, block: {successor_todo_ids: []}, target_status: "done", normalized_status: "done"};
test("explicit metadata uses required continuation and optional recovery codecs even outside finalization", () => {
  for (const invalid of [{completion_continuation: "bogus"}, {completion_continuation: ""},
    {completion_recovery: "bogus"}, {completion_recovery: " "}, {completion_recovery: 1}]) {
    assert.throws(() => buildTodoCompletionMetadataUpdates({...metadata, normalized_status: null, ...invalid}),
      EffectRuntimeRequestError);
  }
  assert.deepEqual(buildTodoCompletionMetadataUpdates({...metadata, no_followup: true,
    completion_continuation: " NO_FOLLOWUP ", completion_recovery: " SAME_TURN_TERMINAL_CLOSEOUT "}).updates,
    {completion_continuation: "no_followup", completion_recovery: "same_turn_terminal_closeout"});
  assert.deepEqual(buildTodoCompletionMetadataUpdates({...metadata, completion_recovery: ""}).updates,
    {completion_continuation: "active_goal"});
});

test("metadata must agree with effective intent and known successors", () => {
  const successor = {successor_todo_ids: ["todo_next"]};
  for (const invalid of [
    {completion_continuation: "no_followup", ...successor}, {completion_continuation: "no_followup"},
    {completion_continuation: "successor", no_followup: true},
    {completion_continuation: "successor", successor_todo_ids: []},
    {completion_continuation: "active_goal", no_followup: true},
    {completion_continuation: "active_goal", block: successor, normalized_status: null},
    {completion_recovery: "same_turn_terminal_closeout"},
    {completion_recovery: "lifecycle_reentry_terminal_closeout", ...successor},
    {block: {...active, ...successor}, completion_recovery: "same_turn_terminal_closeout"},
    {block: {...active, completion_recovery: "same_turn_terminal_closeout"}},
    {block: active, no_followup: true},
    {completion_continuation: "active_goal", completion_recovery: "same_turn_terminal_closeout"},
  ]) {
    assert.throws(() => buildTodoCompletionMetadataUpdates({...metadata, ...invalid}), EffectRuntimeRequestError);
  }
  for (const successor_todo_ids of [undefined, null]) {
    assert.deepEqual(buildTodoCompletionMetadataUpdates({...metadata, block: successor, successor_todo_ids}).updates,
      {completion_continuation: "successor"});
  }
  // The transaction selects a new successor before its ids are allocated.
  assert.deepEqual(buildTodoCompletionMetadataUpdates({...metadata, completion_continuation: "successor",
    successor_todo_ids: null}).updates, {completion_continuation: "successor"});
});

test("metadata preserves a selected legacy flag and respects an explicit field clear", () => {
  const block = {no_followup: true, successor_todo_ids: []};
  const request = {...metadata, block, no_followup: false, successor_todo_ids: null};
  assert.deepEqual(buildTodoCompletionMetadataUpdates({...request, completion_continuation: "no_followup"}).updates,
    {completion_continuation: "no_followup"});
  assert.deepEqual(buildTodoCompletionMetadataUpdates(request).updates, {completion_continuation: "active_goal"});
  assert.deepEqual(buildTodoCompletionMetadataUpdates({...metadata, block: {...block, completion_continuation: "no_followup"},
    completion_recovery: "same_turn_terminal_closeout"}).updates, {completion_recovery: "same_turn_terminal_closeout"});
});

function* observations(): Generator<TodoCompletionStateObservation> {
  const flags = [false, true];
  for (const status of ["open", "done", "blocked", "deferred"] as const)
  for (const storedNoFollowup of flags)
  for (const storedContinuation of [null, "active_goal", "successor", "no_followup"] as const)
  for (const hasSuccessor of flags)
  for (const requestedNoFollowup of flags)
  for (const lifecycle of flags) {
    yield {status, storedNoFollowup, storedContinuation, hasSuccessor, requestedNoFollowup, lifecycle};
  }
}

// Specify admissible prior records and the four ordinary intents independently of guard order.
function expectedState(o: TodoCompletionStateObservation) {
  const {status, storedContinuation: prior, storedNoFollowup: stored, requestedNoFollowup: close,
    hasSuccessor: next, lifecycle} = o;
  const allowed = stored ? [null, "no_followup"] : [null, "active_goal", "successor"];
  if (status === "done" && !allowed.includes(prior)) return {kind: "reject", code: "contradictory"};
  const intent = ["active_goal", "successor", "no_followup", null][2 * Number(close || stored) + Number(next)];
  if (intent === null) return {kind: "reject", code: "both"};
  if (status === "done" && prior === "active_goal" && !stored && close && !next) {
    return {kind: "accept", continuation: "no_followup",
      recovery: lifecycle ? "lifecycle_reentry_terminal_closeout" : "same_turn_terminal_closeout"};
  }
  return lifecycle ? {kind: "reject", code: "lifecycle"} : {kind: "accept", continuation: intent, recovery: null};
}

test("all 256 observations agree with the specification and decoded selector", () => {
  let count = 0;
  for (const o of observations()) {
    const expected = expectedState(o);
    assert.deepEqual(classifyTodoCompletionState(o), expected, JSON.stringify(o));
    const evaluate = () => selectTodoCompletionState({schema_version,
      todo: {status: o.status, no_followup: o.storedNoFollowup, completion_continuation: o.storedContinuation},
      requested_no_followup: o.requestedNoFollowup, has_successor: o.hasSuccessor,
      completion_identity_source: o.lifecycle ? "lifecycle_reentry" : "turn_settlement"});
    if (expected.kind === "reject") assert.throws(evaluate, EffectRuntimeRequestError);
    else assert.deepEqual(evaluate(), {schema_version: "loopx_todo_completion_state_result_v0",
      continuation: expected.continuation, recovery: expected.recovery});
    count++;
  }
  assert.equal(count, 256);
});

test("Lean checks every completion state decision by definitional equality", t => {
  const model = readFileSync(new URL("../models/completion_state/CompletionState.lean", import.meta.url), "utf8");
  const input = [model, "open CompletionState"];
  const option = (value: string | null) => value === null ? "none" : `(some .${value})`;
  for (const o of observations()) {
    const fields = [`.${o.status}`, o.storedNoFollowup, option(o.storedContinuation),
      o.hasSuccessor, o.requestedNoFollowup, o.lifecycle];
    const d = classifyTodoCompletionState(o);
    const result = d.kind === "reject" ? `.reject .${d.code}` : `.accept .${d.continuation} ${option(d.recovery)}`;
    input.push(`example : classifyState ⟨${fields.join(", ")}⟩ = ${result} := rfl`);
  }
  const check = spawnSync(process.env.LEAN_BIN ?? "lean", ["-DwarningAsError=true", "--stdin"],
    {input: input.join("\n") + "\n", encoding: "utf8"});
  if (check.error && "code" in check.error && check.error.code === "ENOENT") return t.skip("Lean is not installed");
  assert.ifError(check.error);
  assert.equal(check.status, 0, check.stdout + check.stderr);
  const theorems = [...model.matchAll(/^theorem (\w+)/gm)].map(match => match[1]);
  assert.equal(theorems.length, 11);
  assert.deepEqual(check.stdout.trim().split("\n"),
    theorems.map(name => `'CompletionState.${name}' does not depend on any axioms`));
});

for (const Store of [FileAuthorityStore, SqliteAuthorityStore]) {
  for (const scenario of ["closeout", "repair", "contradiction", "unauthorized repair"]) {
    test(`${Store.name}: reopened ${scenario} and independent operation receipt`, async t => {
      const root = await mkdtemp(join(tmpdir(), "completion-state-"));
      const reopen = () => {
        if (Store === SqliteAuthorityStore) closeAllSqliteAuthorityHandles();
        return new Store(root, goal_id);
      };
      t.after(async () => {
        if (Store === SqliteAuthorityStore) closeAllSqliteAuthorityHandles();
        await rm(root, {recursive: true, force: true});
      });
      const goal_id = "goal-state", todo_id = "todo_state";
      const close = scenario === "closeout" || scenario === "contradiction";
      const repair = scenario === "repair";
      const key = close ? localTodoCompletionIdentity(goal_id, todo_id) : "original-turn";
      // Legacy read records admit raw status spellings. Native records require canonical status.
      const todo = {schema_version: "todo_item_v0", todo_id, role: "agent", source_section: "Agent Todo",
        text: "Accepted work", archive_state: "active", claimed_by: "agent-a", done: true,
        status: close ? "DONE" : "done", completed_at: "2026-09-01T00:00:00Z", completion_turn_key: key,
        no_followup: !close, successor_todo_ids: [],
        completion_continuation: close ? scenario === "contradiction" ? "no_followup" : "active_goal" : null};
      const projection = {goal_id, handoff_mode: "soft_claim", todos: [todo], leases: [],
        todo_read_model: coordinationTodoReadModel([todo], TODO_CANONICAL_READ_RECORD_SCHEMA)};
      const seed = await reopen().commitAuthority({operation_id: "seed", expected_provider_revision: null,
        next_projection: projection, events: [], receipts: [{imported: true}]});
      assert.equal(seed.status, "applied");
      const input: CoordinationTodoTerminalLifecycleInput = {
        goal_id, todo_id, command: "complete", expected_role: "agent", actor_agent_id: "agent-a",
        ...(repair ? {operation_identity: {kind: "completion_turn"}, requested_completion_identity_source: "turn_settlement"}
          : {operation_identity: {kind: "explicit", operation_id: "reentry"}, requested_completion_identity_source: "lifecycle_reentry"}),
        registered_agents: ["agent-a"], lifecycle_grants: [], authority_reason: null, decision_outcome: null,
        lease_idempotency_key: null, lease_expected_version: null, allow_user_gate_auto_acquire: false,
        requested_no_followup: close, requested_completion_turn_key: key,
        linked_successor_todo_ids: [], successor_intents: [], note: null, evidence: null, reason: null,
        clear_claim: false, validation_declaration: null, validation_receipt: null,
        completion_policy_request: null, dry_run: false, now: new Date("2026-09-07T07:00:00Z"),
      };
      const operation = close || repair ? completionTurnOperationId(input, close) : "reentry";
      const observe = async () => {
        const head = await reopen().loadAuthority();
        const scan = await reopen().scanCommitted(null, 3);
        assert.equal(head.status, "loaded");
        assert.equal(scan.status, "page");
        return {head, transactions: scan.transactions, receipt: await reopen().readReceipt(operation)};
      };
      const before = await observe();
      assert.deepEqual(before.head.head, projection);
      assert.deepEqual(before.receipt, {status: "missing"});
      const result = await execute(reopen(), input);
      if (scenario === "contradiction" || scenario === "unauthorized repair") {
        assert.equal(result.status, "failed", JSON.stringify(result));
        assert.equal(result.reason_code, "invalid_todo_completion_transaction");
        assert.match(String(result.reason), close ? /active_goal/ : /lifecycle reentry/);
        assert.deepEqual(await observe(), before);
        return;
      }
      assert.equal(result.status, "applied", JSON.stringify(result));
      assert.equal(result.changed, true);
      const recovery = close ? "lifecycle_reentry_terminal_closeout" : null;
      assert.equal(result.completion_recovery, recovery);
      assert.equal(result.completion_continuation, "no_followup");
      const after = await observe();
      assert.deepEqual(after.transactions.map(tx => tx.operation_id), ["seed", operation]);
      assert.deepEqual(after.transactions[0], before.transactions[0]);
      assert.deepEqual(after.transactions[1].projection, after.head.head);
      assert.equal(after.head.cursor, result.cursor);
      assert.deepEqual(after.head.head.todos, [{...todo, no_followup: true, completion_continuation: "no_followup",
        ...(close ? {completion_recovery: recovery, updated_at: "2026-09-07T07:00:00Z"} : {})}]);
      assert.deepEqual(after.receipt, {status: "found", cursor: after.head.cursor,
        provider_revision: after.head.provider_revision, receipts: [result.original_receipt]});
      assert.equal(after.receipt.status, "found");
      assert.deepEqual(after.receipt.receipts, after.transactions[1].receipts);
      assert.partialDeepStrictEqual(after.receipt.receipts[0], {operation_id: operation, goal_id, todo_id,
        command: "complete", result: {todo_id, changed: true, completed_at: todo.completed_at,
          completion_identity_key: key, completion_identity_source: input.requested_completion_identity_source,
          completion_continuation: "no_followup", completion_recovery: recovery}});
      const replay = await execute(reopen(), input);
      assert.equal(replay.status, "replayed");
      assert.equal(replay.changed, false);
      assert.deepEqual(replay.original_receipt, result.original_receipt);
      assert.deepEqual(await observe(), after);
    });
  }
}
