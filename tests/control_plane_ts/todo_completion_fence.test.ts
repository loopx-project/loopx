import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { readFileSync } from "node:fs";
import test from "node:test";

import { FileAuthorityStore } from "../../loopx/control_plane/coordination/file_authority_store.ts";
import { SqliteAuthorityStore } from "../../loopx/control_plane/coordination/sqlite_authority_store.ts";
import {
  closeAllSqliteAuthorityHandles as closeSqliteAuthorityPools,
  configureSqliteAuthorityPool, resetSqliteAuthorityPool,
} from "../../loopx/control_plane/coordination/sqlite_authority_pool.ts";
import {
  completionTurnOperationId, executeCoordinationTodoTerminalLifecycle as execute,
  type CoordinationTodoTerminalLifecycleInput,
} from "../../loopx/control_plane/coordination/todo_terminal_lifecycle.ts";
import type { JsonObject } from "../../loopx/control_plane/effect_program.ts";
import { authorityProjectionFixture } from "./authority_projection_fixture.ts";
import {
  classifyTodoCompletionFence, type TodoCompletionFenceObservation,
  evaluateTodoCompletionFence,
  localTodoCompletionIdentity,
  TODO_COMPLETION_FENCE_REQUEST_SCHEMA,
} from "../../loopx/control_plane/todos/completion_fence.ts";

const fixture = JSON.parse(
  readFileSync(
    new URL(
      "../fixtures/control_plane/todo_completion_fence_characterization_v0.json",
      import.meta.url,
    ),
    "utf8",
  ),
) as {
  schema_version: string;
  source_baseline: string;
  cases: Array<{
    name: string;
    request: Record<string, unknown>;
    expected_result?: Record<string, unknown>;
    expected_error?: string;
  }>;
};

test("surviving materialized completion-fence characterization remains exact", () => {
  assert.equal(
    fixture.schema_version,
    "loopx_todo_completion_fence_characterization_v0",
  );
  assert.equal(fixture.source_baseline, "58adc1783");
  assert.equal(fixture.cases.length >= 7, true);
  for (const item of fixture.cases) {
    if (item.expected_error) {
      assert.throws(
        () => evaluateTodoCompletionFence(item.request),
        (error: unknown) =>
          error instanceof Error && error.message === item.expected_error,
        item.name,
      );
      continue;
    }
    assert.deepEqual(
      evaluateTodoCompletionFence(item.request),
      item.expected_result,
      item.name,
    );
  }
});

test("terminal closeout rejects missing and contradictory durable state", () => {
  const base = {
    schema_version: TODO_COMPLETION_FENCE_REQUEST_SCHEMA,
    projection_source: "materialized",
    todo: {
      status: "done",
      no_followup: false,
      completion_continuation: null,
      completion_turn_key: "turn-a",
      successor_todo_ids: [],
    },
    requested_no_followup: true,
    requested_completion_turn_key: "turn-a",
  };
  assert.throws(
    () => evaluateTodoCompletionFence(base),
    /missing completion_continuation/,
  );
  assert.throws(
    () =>
      evaluateTodoCompletionFence({
        ...base,
        todo: { ...base.todo, completion_continuation: "no_followup" },
      }),
    /completion_continuation=active_goal/,
  );
});

test("runtime decoder rejects malformed authority input before evaluation", () => {
  const valid = fixture.cases[0].request;
  assert.throws(
    () =>
      evaluateTodoCompletionFence({
        ...valid,
        schema_version: "loopx_todo_completion_fence_request_v1",
      }),
    /schema mismatch/,
  );
  assert.throws(
    () =>
      evaluateTodoCompletionFence({
        ...valid,
        projection_source: "shadow",
      }),
    /projection_source is unsupported/,
  );
  assert.throws(
    () =>
      evaluateTodoCompletionFence({
        ...valid,
        todo: {
          ...(valid.todo as Record<string, unknown>),
          status: "completed",
        },
      }),
    /todo.status is unsupported/,
  );
  assert.throws(
    () =>
      evaluateTodoCompletionFence({
        ...valid,
        requested_no_followup: "true",
      }),
    /requested_no_followup must be a boolean/,
  );
});

test("evaluation is input-immutable and normalizes persisted metadata", () => {
  const request = {
    schema_version: TODO_COMPLETION_FENCE_REQUEST_SCHEMA,
    projection_source: "materialized",
    todo: {
      status: "DONE",
      no_followup: "YES",
      completion_continuation: "NO_FOLLOWUP",
      completion_turn_key: "turn-a",
      successor_todo_ids: [],
    },
    requested_no_followup: true,
    requested_completion_turn_key: "turn-a",
  };
  const before = structuredClone(request);

  const result = evaluateTodoCompletionFence(request);

  assert.equal(result.outcome, "replay");
  assert.equal(result.completion_continuation, "no_followup");
  assert.deepEqual(request, before);
});

test("unscoped completion identity is stable and repairs a legacy terminal gap", () => {
  const identity = localTodoCompletionIdentity(
    "goal-example",
    "todo_legacy001",
  );
  assert.match(identity, /^local_completion_[0-9a-f]{32}$/);
  assert.deepEqual(
    evaluateTodoCompletionFence({
      schema_version: TODO_COMPLETION_FENCE_REQUEST_SCHEMA,
      projection_source: "materialized",
      goal_id: "goal-example",
      todo_id: "todo_legacy001",
      todo: {
        status: "done",
        no_followup: false,
        completion_continuation: "active_goal",
        completion_turn_key: null,
        successor_todo_ids: [],
      },
      requested_no_followup: true,
      requested_completion_turn_key: identity,
      requested_completion_identity_source: "lifecycle_reentry",
    }),
    {
      schema_version: "loopx_todo_completion_fence_result_v0",
      outcome: "continue",
      reason: "unscoped_completion_identity_repair",
      status: "done",
      terminal_before_request: true,
      completion_continuation: "active_goal",
    },
  );
});

test("lifecycle reentry rejects invented identities and open Todos", () => {
  const base = {
    schema_version: TODO_COMPLETION_FENCE_REQUEST_SCHEMA,
    projection_source: "materialized",
    goal_id: "goal-example",
    todo_id: "todo_legacy001",
    todo: {
      status: "done",
      no_followup: false,
      completion_continuation: "active_goal",
      completion_turn_key: null,
      successor_todo_ids: [],
    },
    requested_no_followup: true,
    requested_completion_turn_key: "local_completion_00000000000000000000000000000000",
    requested_completion_identity_source: "lifecycle_reentry",
  };
  assert.throws(
    () => evaluateTodoCompletionFence(base),
    /different completion_turn_key/,
  );
  assert.throws(
    () =>
      evaluateTodoCompletionFence({
        ...base,
        todo: { ...base.todo, status: "open" },
      }),
    /requires an already completed Todo/,
  );
});

const goal_id = "goal-fence", todo_id = "todo_fence";
const localKey = localTodoCompletionIdentity(goal_id, todo_id);
const legacy = {
  schema_version: TODO_COMPLETION_FENCE_REQUEST_SCHEMA, projection_source: "materialized",
  goal_id, todo_id, requested_no_followup: true, requested_completion_turn_key: null,
  todo: {status: "done", no_followup: true, completion_continuation: null,
    completion_turn_key: "original-turn", successor_todo_ids: []},
};

test("non-closeout lifecycle reentry cannot repair an unscoped identity or replay", () => {
  for (const completion_turn_key of [null, localKey]) {
    for (const completion_continuation of [null, "active_goal", "no_followup"]) {
      assert.throws(() => evaluateTodoCompletionFence({...legacy, requested_no_followup: false,
        requested_completion_turn_key: localKey, requested_completion_identity_source: "lifecycle_reentry",
        todo: {...legacy.todo, completion_turn_key, completion_continuation,
          no_followup: completion_continuation === "no_followup"}}),
      /Todo lifecycle reentry requires terminal closeout \(--no-follow-up\)/);
    }
  }
});

test("a persisted no_followup flag cannot hide successors or missing continuation", () => {
  for (const requested_completion_turn_key of [null, "original-turn"]) {
    const request = {...legacy, requested_completion_turn_key};
    for (const completion_continuation of [null, "active_goal", "successor", "no_followup"]) {
      assert.throws(() => evaluateTodoCompletionFence({...request, todo: {...legacy.todo,
        completion_continuation, successor_todo_ids: ["todo_next"]}}), /cannot replace an existing successor/);
    }
    assert.throws(() => evaluateTodoCompletionFence(request), /missing completion_continuation/);
    assert.throws(() => evaluateTodoCompletionFence({...request, todo: {...legacy.todo,
      completion_continuation: "successor"}}), /completion_continuation=active_goal/);
    assert.throws(() => evaluateTodoCompletionFence({...request, todo: {...legacy.todo,
      completion_continuation: "active_goal"}}), /contradicts no_followup/);
  }
});

test("only ordinary reads can replay a closed Todo without a turn key", () => {
  const request = {...legacy, todo: {...legacy.todo, completion_continuation: "no_followup"}};
  assert.equal(evaluateTodoCompletionFence(request).outcome, "replay");
  assert.throws(() => evaluateTodoCompletionFence({...request,
    requested_completion_identity_source: "lifecycle_reentry"}), /original completion_turn_key/);
});

for (const provider of ["file", "sqlite"]) {
  for (const repair of [true, false]) {
    test(`${provider}: reopened ${repair ? "untyped repair" : "lifecycle reentry"} commits once`, async t => {
      const root = await mkdtemp(join(tmpdir(), "loopx-fence-"));
      const sqlite = provider === "sqlite";
      if (sqlite) configureSqliteAuthorityPool({enabled: true});
      t.after(async () => {
        if (sqlite) resetSqliteAuthorityPool();
        await rm(root, {recursive: true, force: true});
      });
      const reopen = () => {
        if (sqlite) closeSqliteAuthorityPools();
        return sqlite ? new SqliteAuthorityStore(root, goal_id) : new FileAuthorityStore(root, goal_id);
      };
      const key = repair ? "original-turn" : localKey;
      const todo = {...legacy.todo, schema_version: "todo_item_v0", todo_id, role: "agent",
        text: "Retain accepted work", done: true, archive_state: "active", source_section: "Agent Todo",
        claimed_by: "agent-a", completed_at: "2026-09-01T00:00:00Z", completion_turn_key: key,
        no_followup: repair, completion_continuation: repair ? null : "active_goal"};
      const seed = await reopen().commitAuthority({operation_id: "seed", expected_provider_revision: null,
        next_projection: authorityProjectionFixture(goal_id, [todo], [], "legacy", {handoff_mode: "soft_claim"}),
        events: [], receipts: [{imported: true}]});
      assert.equal(seed.status, "applied");
      const request = (reentry: boolean, close: boolean): CoordinationTodoTerminalLifecycleInput => ({
        goal_id, todo_id, expected_role: "agent", command: "complete", actor_agent_id: "agent-a",
        ...(reentry
          ? {operation_identity: {kind: "explicit", operation_id: "reentry"}, requested_completion_identity_source: "lifecycle_reentry"}
          : {operation_identity: {kind: "completion_turn"}, requested_completion_identity_source: "turn_settlement"}),
        registered_agents: ["agent-a"], lifecycle_grants: [], authority_reason: null, decision_outcome: null,
        lease_idempotency_key: null, lease_expected_version: null, allow_user_gate_auto_acquire: false,
        requested_no_followup: close, requested_completion_turn_key: key,
        linked_successor_todo_ids: [], successor_intents: [], note: null, evidence: null, reason: null,
        clear_claim: false, validation_declaration: null, validation_receipt: null,
        completion_policy_request: null, dry_run: false, now: new Date("2026-09-07T07:00:00Z"),
      });
      const valid = request(!repair, !repair);
      const operation = completionTurnOperationId(valid, !repair);
      const observe = async () => {
        const store = reopen();
        const head = await store.loadAuthority(), scan = await store.scanCommitted(null, 3);
        assert.equal(head.status, "loaded");
        assert.equal(scan.status, "page");
        const last = scan.transactions.at(-1)!;
        assert.deepEqual(last.projection, head.head);
        assert.equal(last.cursor, head.cursor);
        assert.equal(last.provider_revision, head.provider_revision);
        for (const tx of scan.transactions) {
          assert.deepEqual(await store.readReceipt(tx.operation_id), {status: "found", cursor: tx.cursor,
            provider_revision: tx.provider_revision, receipts: tx.receipts});
        }
        return {head, scan, seed: await store.readReceipt("seed"), receipt: await store.readReceipt(operation)};
      };
      const before = await observe();
      assert.equal(before.head.cursor, seed.cursor);
      assert.deepEqual(before.receipt, {status: "missing"});
      for (const invalid of repair ? [request(false, true), request(true, false)] : [request(true, false)]) {
        const failed = await execute(reopen(), invalid);
        assert.equal(failed.status, "failed", JSON.stringify(failed));
        assert.match(String(failed.reason), invalid.requested_no_followup
          ? /missing completion_continuation/ : /requires terminal closeout/);
        assert.deepEqual(await observe(), before);
        assert.deepEqual(await reopen().readReceipt(invalid.requested_no_followup
          ? completionTurnOperationId(invalid, true) : "reentry"), {status: "missing"});
      }
      const result = await execute(reopen(), valid);
      assert.equal(result.status, "applied", JSON.stringify(result));
      const after = await observe();
      assert.notEqual(after.head.cursor, before.head.cursor);
      assert.deepEqual(after.seed, before.seed);
      assert.deepEqual(after.scan.transactions.map(tx => tx.operation_id), ["seed", operation]);
      assert.deepEqual(after.scan.transactions[0], before.scan.transactions[0]);
      assert.equal(after.receipt.status, "found");
      assert.equal(result.cursor, after.head.cursor);
      assert.deepEqual(after.receipt.receipts, [result.original_receipt]);
      assert.deepEqual(after.head.head.todos, [{...(before.head.head.todos as JsonObject[])[0],
        no_followup: true, completion_continuation: "no_followup", ...(repair ? {} :
          {completion_recovery: "lifecycle_reentry_terminal_closeout", updated_at: "2026-09-07T07:00:00Z"})}]);
      const replay = await execute(reopen(), valid);
      assert.equal(replay.status, "replayed");
      assert.deepEqual(replay.original_receipt, result.original_receipt);
      assert.equal(replay.completion_continuation, "no_followup");
      assert.equal(replay.completion_recovery, repair ? null : "lifecycle_reentry_terminal_closeout");
      assert.deepEqual(await observe(), after);
    });
  }
}

// Specify the admissible end states first, then order diagnostics for invalid cells.
function expected(o: TodoCompletionFenceObservation): string {
  const {status, storedNoFollowup: stored, continuation: c, hasSuccessor: successor,
    requestedNoFollowup: close, turnKeyRelation: key, identitySource: source} = o;
  const lifecycle = source === "lifecycle_reentry";
  const same = key === "same_non_null", absent = key === "req_null";
  const local = lifecycle && key === "diff_local_match";
  if (status !== "done") return lifecycle
    ? close ? "reject needs_done" : "reject needs_closeout" : "continue not_terminal";
  if (!close && lifecycle) return "reject needs_closeout";
  if (!(absent || same || local)) return "reject different_key";
  if (!close) return c === null ? "continue untyped_completion_repair" : "replay already_terminal";
  if (!successor && stored && c === "no_followup" && (!lifecycle || same || local)) {
    return "replay already_terminal";
  }
  if (!successor && !stored && c === "active_goal" && (same || local)) {
    if (same && !lifecycle) return "continue same_turn_terminal_upgrade";
    return local ? "continue unscoped_completion_identity_repair" : "continue lifecycle_reentry_terminal_upgrade";
  }
  if (successor) return "reject has_successor";
  if (c === null) return "reject missing_continuation";
  if (c === "successor" || c === "no_followup" && !stored) return "reject needs_active_goal";
  if (c === "active_goal" && stored) return "reject contradictory";
  return "reject needs_key";
}

function* observations(): Generator<TodoCompletionFenceObservation> {
  const flags = [false, true];
  for (const status of ["open", "done", "blocked", "deferred"] as const)
  for (const storedNoFollowup of flags)
  for (const continuation of [null, "active_goal", "successor", "no_followup"] as const)
  for (const hasSuccessor of flags)
  for (const requestedNoFollowup of flags)
  for (const turnKeyRelation of ["req_null", "same_non_null", "diff_local_match", "diff_other"] as const)
  for (const identitySource of ["other", "lifecycle_reentry"] as const) {
    yield {status, storedNoFollowup, continuation, hasSuccessor, requestedNoFollowup, turnKeyRelation, identitySource};
  }
}

test("all 1024 cells agree with the independent specification and materialized evaluator", () => {
  let count = 0;
  for (const o of observations()) {
    const d = classifyTodoCompletionFence(o);
    assert.equal(`${d.kind} ${d.kind === "reject" ? d.code : d.reason}`, expected(o), JSON.stringify(o));
    const key = o.turnKeyRelation;
    const evaluate = () => evaluateTodoCompletionFence({...legacy,
      todo: {status: o.status, no_followup: o.storedNoFollowup, completion_continuation: o.continuation,
        successor_todo_ids: o.hasSuccessor ? ["todo_next"] : [],
        completion_turn_key: key === "diff_local_match" ? null : "original-turn"},
      requested_completion_turn_key: key === "req_null" ? null : key === "same_non_null" ? "original-turn" : localKey,
      requested_completion_identity_source: o.identitySource === "other" ? null : o.identitySource,
      requested_no_followup: o.requestedNoFollowup});
    if (d.kind === "reject") assert.throws(evaluate, {name: "EffectRuntimeRequestError"});
    else {
      const result = evaluate();
      assert.equal(result.outcome, d.kind);
      assert.equal(result.reason, d.reason);
    }
    count++;
  }
  assert.equal(count, 1024);
});

test("Lean checks every TypeScript decision by definitional equality", t => {
  const model = readFileSync(new URL("../models/completion_fence/CompletionFence.lean", import.meta.url), "utf8");
  const input = [model, "open CompletionFence"];
  for (const o of observations()) {
    const d = classifyTodoCompletionFence(o);
    const fields = [`.${o.status}`, o.storedNoFollowup, `.${o.continuation ?? "none"}`,
      o.hasSuccessor, o.requestedNoFollowup, `.${o.turnKeyRelation}`, `.${o.identitySource}`];
    input.push(`example : classifyFence ⟨${fields.join(", ")}⟩ = .${d.kind} .${d.kind === "reject" ? d.code : d.reason} := rfl`);
  }
  const check = spawnSync(process.env.LEAN_BIN ?? "lean", ["-DwarningAsError=true", "--stdin"],
    {input: input.join("\n") + "\n", encoding: "utf8"});
  if (check.error && "code" in check.error && check.error.code === "ENOENT") return t.skip("Lean is not installed");
  assert.ifError(check.error);
  assert.equal(check.status, 0, check.stdout + check.stderr);
  assert.doesNotMatch(check.stdout, /depends on axioms/);
  assert.equal(check.stdout.match(/does not depend on any axioms/g)?.length, 10);
});
