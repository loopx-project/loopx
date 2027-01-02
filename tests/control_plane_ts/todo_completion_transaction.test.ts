import assert from "node:assert/strict";
import test from "node:test";
import {spawnSync} from "node:child_process";
import {readFileSync} from "node:fs";
import {mkdtemp, rm} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {authorityProjectionFixture} from "./authority_projection_fixture.ts";
import {canonicalAuthoritySha256} from "../../loopx/control_plane/coordination/authority_store_codec.ts";
import {FileAuthorityStore} from "../../loopx/control_plane/coordination/file_authority_store.ts";
import {SqliteAuthorityStore} from "../../loopx/control_plane/coordination/sqlite_authority_store.ts";
import {closeAllSqliteAuthorityHandles} from "../../loopx/control_plane/coordination/sqlite_authority_pool.ts";
import {executeCoordinationTodoTerminalLifecycle as execute,
  type CoordinationTodoTerminalLifecycleInput} from "../../loopx/control_plane/coordination/todo_terminal_lifecycle.ts";

import {
  classifyValidationReceipt,
  type ValidationReceiptObservation,
  reduceTodoCompletionTransaction,
  TODO_COMPLETION_TRANSACTION_REQUEST_SCHEMA,
} from "../../loopx/control_plane/todos/completion_transaction.ts";

const baseTodo = {
  status: "open",
  no_followup: null,
  completion_continuation: null,
  completion_turn_key: null,
  successor_todo_ids: [],
  validation_command: null,
  validation_command_argv: null,
  validation_label: null,
  validation_timeout_seconds: null,
};

function request(overrides: Record<string, unknown> = {}) {
  return {
    schema_version: TODO_COMPLETION_TRANSACTION_REQUEST_SCHEMA,
    goal_id: "goal-example",
    todo_id: "todo_example001",
    projection_source: "materialized",
    todo: { ...baseTodo },
    requested_no_followup: false,
    requested_completion_turn_key: null,
    requested_completion_identity_source: null,
    requested_has_successor: false,
    dry_run: false,
    validation_receipt: null,
    ...overrides,
  };
}

const completionPolicyRequest = {
  schema_version: "loopx_todo_completion_policy_request_v0",
  goal_id: "goal-example",
  agent_model: "peer_v1",
  claimed_by: "agent-a",
  registered_agents: ["agent-a"],
  next_claimed_by: null,
  next_agent_todo: "Continue the bounded migration.",
  next_continuation_policy: "same_agent_non_delivery",
  next_excluded_agents: [],
  self_merged: false,
  evidence: "focused validation passed",
  linked_successors: [],
};

test("open completion commits in one reduction with a stable local identity", () => {
  const result = reduceTodoCompletionTransaction(request());

  assert.equal(result.decision, "commit");
  assert.ok(typeof result.completion_identity_key === "string");
  assert.match(
    result.completion_identity_key,
    /^local_completion_[0-9a-f]{32}$/,
  );
  assert.equal(result.completion_identity_source, "unscoped_completion");
  assert.deepEqual(result.fence, {
    schema_version: "loopx_todo_completion_fence_result_v0",
    outcome: "continue",
    reason: "not_terminal",
    status: "open",
    terminal_before_request: false,
    completion_continuation: null,
  });
  assert.deepEqual(result.completion_state, {
    continuation: "active_goal",
    recovery: null,
  });
  assert.deepEqual(result.metadata_updates, {
    completion_continuation: "active_goal",
    completion_receipt_id: result.metadata_updates.completion_receipt_id,
  });
  assert.match(String(result.metadata_updates.completion_receipt_id), /^tcw_[0-9a-f]{64}$/);
});

test("committed completion receipt ids separate phases and retain stable scope", () => {
  const ordinaryRequest = request({requested_completion_turn_key: "turn-a",
    requested_completion_identity_source: "turn_settlement"});
  const ordinary = reduceTodoCompletionTransaction(ordinaryRequest);
  const repeated = reduceTodoCompletionTransaction(ordinaryRequest);
  const closeout = reduceTodoCompletionTransaction(request({
    todo: {...baseTodo, status: "done", completion_continuation: "active_goal",
      completion_turn_key: "turn-a"},
    requested_completion_turn_key: "turn-a",
    requested_completion_identity_source: "turn_settlement",
    requested_no_followup: true,
  }));
  const anotherTurn = reduceTodoCompletionTransaction({...ordinaryRequest,
    requested_completion_turn_key: "turn-b"});
  const anotherGoal = reduceTodoCompletionTransaction({...ordinaryRequest, goal_id: "goal-b"});
  const [ordinaryCommit, repeatedCommit, closeoutCommit, anotherTurnCommit, anotherGoalCommit] = [
    ordinary, repeated, closeout, anotherTurn, anotherGoal,
  ].map(result => {
    assert.equal(result.decision, "commit");
    assert.match(String(result.metadata_updates.completion_receipt_id), /^tcw_[0-9a-f]{64}$/);
    return result;
  });
  assert.equal(ordinaryCommit.metadata_updates.completion_receipt_id,
    repeatedCommit.metadata_updates.completion_receipt_id);
  assert.equal(new Set([ordinaryCommit, closeoutCommit, anotherTurnCommit, anotherGoalCommit].map(
    result => result.metadata_updates.completion_receipt_id)).size, 4);
});

test("declared validation is one external effect between two reductions", () => {
  const pending = reduceTodoCompletionTransaction(
    request({
      todo: {
        ...baseTodo,
        validation_command_argv: ["python", "-c", "pass"],
        validation_label: "focused smoke",
        validation_timeout_seconds: "5",
        task_repository: "git:github.com/example/repo-b",
      },
    }),
  );

  assert.deepEqual(pending, {
    schema_version: "loopx_todo_completion_transaction_result_v0",
    decision: "execute_validation",
    completion_identity_key: pending.completion_identity_key,
    completion_identity_source: "unscoped_completion",
    fence: pending.fence,
    validation_effect: {
      kind: "caller_validation",
      validation_command: null,
      validation_argv: ["python", "-c", "pass"],
      validation_label: "focused smoke",
      validation_timeout_seconds: 5,
      task_repository: "git:github.com/example/repo-b",
    },
  });

  const committed = reduceTodoCompletionTransaction(
    request({
      todo: {
        ...baseTodo,
        validation_command_argv: ["python", "-c", "pass"],
        validation_label: "focused smoke",
        validation_timeout_seconds: "5",
      },
      validation_receipt: {
        schema_version: "issue_fix_validation_command_v0",
        command_label: "focused smoke",
        exit_code: 0,
        passed: true,
        stdout_captured: false,
        stderr_captured: false,
        local_path_captured: false,
      },
    }),
  );
  assert.equal(committed.decision, "commit");
  assert.equal(committed.validation_receipt?.passed, true);

  const rejected = reduceTodoCompletionTransaction(
    request({
      todo: {
        ...baseTodo,
        validation_command_argv: ["python", "-c", "pass"],
      },
      validation_receipt: {
        schema_version: "issue_fix_validation_command_v0",
        command_label: "todo completion validation",
        exit_code: 1,
        passed: false,
        stdout_captured: false,
        stderr_captured: false,
        local_path_captured: false,
      },
    }),
  );
  assert.equal(rejected.decision, "reject");
  assert.equal(rejected.failure.kind, "validation_failed");
  assert.equal(rejected.failure.validation_receipt.passed, false);
});

test("revised validators reject stale or unbound validation receipts", () => {
  const todo = {
    ...baseTodo,
    validation_command_argv: ["python", "-c", "pass"],
    validation_label: "revised smoke",
    completion_validation_revision: 1,
  };
  const pending = reduceTodoCompletionTransaction(request({todo}));
  assert.equal(pending.decision, "execute_validation");
  if (pending.decision !== "execute_validation") return;
  const currentDigest = pending.validation_effect.validation_declaration_sha256;
  assert.match(String(currentDigest), /^[a-f0-9]{64}$/u);

  const receipt = {
    schema_version: "issue_fix_validation_command_v0",
    command_label: "revised smoke",
    exit_code: 0,
    passed: true,
    stdout_captured: false,
    stderr_captured: false,
    local_path_captured: false,
  };
  assert.throws(
    () => reduceTodoCompletionTransaction(request({todo, validation_receipt: receipt})),
    /does not match the current validation declaration/,
  );
  assert.throws(
    () => reduceTodoCompletionTransaction(request({
      todo,
      validation_receipt: {
        ...receipt,
        validation_declaration_sha256: "0".repeat(64),
      },
    })),
    /does not match the current validation declaration/,
  );

  const committed = reduceTodoCompletionTransaction(request({
    todo,
    validation_receipt: {
      ...receipt,
      validation_declaration_sha256: currentDigest,
    },
  }));
  assert.equal(committed.decision, "commit");
});

test("completion policy joins the coarse transaction only at commit", () => {
  const pending = reduceTodoCompletionTransaction(
    request({
      todo: {
        ...baseTodo,
        validation_command: "true",
      },
      completion_policy_request: {
        ...completionPolicyRequest,
        claimed_by: "not registered",
      },
    }),
  );
  assert.equal(pending.decision, "execute_validation");
  assert.equal("completion_policy" in pending, false);

  const committed = reduceTodoCompletionTransaction(
    request({ completion_policy_request: completionPolicyRequest }),
  );
  assert.equal(committed.decision, "commit");
  assert.deepEqual(committed.completion_policy, {
    schema_version: "loopx_todo_completion_policy_result_v0",
    effective_claimed_by: "agent-a",
    registered_agents: ["agent-a"],
    effective_next_claimed_by: "agent-a",
    effective_next_excluded_agents: [],
    self_merged: false,
    linked_successor_id: null,
  });

  const policyRejected = reduceTodoCompletionTransaction(
    request({
      completion_policy_request: {
        ...completionPolicyRequest,
        claimed_by: "not registered",
      },
    }),
  );
  assert.equal(policyRejected.decision, "policy_reject");
  assert.deepEqual(policyRejected.completion_policy_failure, {
    schema_version: "loopx_todo_completion_policy_failure_v0",
    kind: "completion_policy_rejected",
    diagnostic_code: "invalid_request",
    summary:
      "claimed_by='not-registered' is not registered for goal " +
      "'goal-example'; registered_agents=agent-a",
  });
});

test("terminal replay bypasses a stale validation declaration", () => {
  const result = reduceTodoCompletionTransaction(
    request({
      todo: {
        ...baseTodo,
        status: "done",
        completion_continuation: "active_goal",
        completion_turn_key: "turn-a",
        validation_command: "false",
      },
      requested_completion_turn_key: "turn-a",
      requested_completion_identity_source: "turn_settlement",
    }),
  );

  assert.equal(result.decision, "replay");
  assert.equal(result.fence.outcome, "replay");
  assert.equal(result.completion_identity_key, "turn-a");
});

test("lifecycle reentry returns the explicit terminal recovery state", () => {
  const localKey = reduceTodoCompletionTransaction(request())
    .completion_identity_key;
  const result = reduceTodoCompletionTransaction(
    request({
      todo: {
        ...baseTodo,
        status: "done",
        completion_continuation: "active_goal",
        completion_turn_key: null,
      },
      requested_no_followup: true,
      requested_completion_turn_key: localKey,
      requested_completion_identity_source: "lifecycle_reentry",
    }),
  );

  assert.equal(result.decision, "commit");
  assert.deepEqual(result.completion_state, {
    continuation: "no_followup",
    recovery: "lifecycle_reentry_terminal_closeout",
  });
  assert.deepEqual(result.metadata_updates, {
    completion_continuation: "no_followup",
    completion_recovery: "lifecycle_reentry_terminal_closeout",
    completion_receipt_id: result.metadata_updates.completion_receipt_id,
  });
});

test("runtime input and validation receipts fail closed", () => {
  assert.throws(
    () =>
      reduceTodoCompletionTransaction(
        request({ requested_no_followup: "true" }),
      ),
    /requested_no_followup must be a boolean/,
  );
  assert.throws(
    () =>
      reduceTodoCompletionTransaction(
        request({
          todo: {
            ...baseTodo,
            validation_command: "true",
          },
          validation_receipt: {
            schema_version: "issue_fix_validation_command_v0",
            command_label: "unsafe receipt",
            exit_code: 0,
            passed: true,
            stdout_captured: true,
            stderr_captured: false,
            local_path_captured: false,
          },
        }),
      ),
    /stdout_captured must be false/,
  );
  assert.throws(
    () =>
      reduceTodoCompletionTransaction(
        request({
          todo: {
            ...baseTodo,
            validation_command: "true",
            validation_label: "authorized smoke",
          },
          validation_receipt: {
            schema_version: "issue_fix_validation_command_v0",
            command_label: "different smoke",
            exit_code: 0,
            passed: true,
            stdout_captured: false,
            stderr_captured: false,
            local_path_captured: false,
          },
        }),
      ),
    /does not match the authorized effect/,
  );
  assert.throws(
    () =>
      reduceTodoCompletionTransaction(
        request({
          todo: {
            ...baseTodo,
            validation_command: "true",
          },
          validation_receipt: {
            schema_version: "issue_fix_validation_command_v0",
            command_label: "todo completion validation",
            exit_code: 1,
            passed: true,
            stdout_captured: false,
            stderr_captured: false,
            local_path_captured: false,
          },
        }),
      ),
    /exit_code and passed must describe the same outcome/,
  );
  assert.throws(
    () =>
      reduceTodoCompletionTransaction(
        request({
          requested_no_followup: true,
          requested_has_successor: true,
        }),
      ),
    /cannot record both no_followup and a successor/,
  );
});

test("completion policy preserves Python-whitespace agent identity and evidence semantics", () => {
  const unicodeRequest = {
    ...completionPolicyRequest,
    claimed_by: "agent\u0085a",
    registered_agents: ["agent\u0085a", "agent-b"],
    next_claimed_by: "agent\u0085b",
    next_continuation_policy: null,
    next_excluded_agents: ["agent\u0085a"],
    self_merged: false,
    evidence: null,
  };

  const normalized = reduceTodoCompletionTransaction(
    request({
      requested_has_successor: true,
      completion_policy_request: unicodeRequest,
    }),
  );
  assert.equal(normalized.decision, "commit");
  assert.deepEqual(normalized.completion_policy, {
    schema_version: "loopx_todo_completion_policy_result_v0",
    effective_claimed_by: "agent-a",
    registered_agents: ["agent-a", "agent-b"],
    effective_next_claimed_by: "agent-b",
    effective_next_excluded_agents: ["agent-a"],
    self_merged: false,
    linked_successor_id: null,
  });

  const continuation = reduceTodoCompletionTransaction(
    request({
      requested_has_successor: true,
      completion_policy_request: {
        ...unicodeRequest,
        next_claimed_by: null,
        next_continuation_policy: "\u0085same_agent_non_delivery\u0085",
        next_excluded_agents: [],
        self_merged: true,
        evidence: "\ufeff",
      },
    }),
  );
  assert.equal(continuation.decision, "commit");
  assert.deepEqual(continuation.completion_policy, {
    schema_version: "loopx_todo_completion_policy_result_v0",
    effective_claimed_by: "agent-a",
    registered_agents: ["agent-a", "agent-b"],
    effective_next_claimed_by: "agent-a",
    effective_next_excluded_agents: [],
    self_merged: true,
    linked_successor_id: null,
  });

  const rejectedEvidence = reduceTodoCompletionTransaction(
    request({
      requested_has_successor: false,
      completion_policy_request: {
        ...unicodeRequest,
        next_claimed_by: null,
        next_agent_todo: null,
        next_excluded_agents: [],
        self_merged: true,
        evidence: "\u0085",
      },
    }),
  );
  assert.equal(rejectedEvidence.decision, "policy_reject");
  assert.match(
    rejectedEvidence.completion_policy_failure.summary,
    /--self-merged requires --evidence/,
  );

  const rejectedAgent = reduceTodoCompletionTransaction(
    request({
      requested_has_successor: true,
      completion_policy_request: {
        ...unicodeRequest,
        claimed_by: "\ufeffagent-a",
      },
    }),
  );
  assert.equal(rejectedAgent.decision, "policy_reject");
  assert.match(
    rejectedAgent.completion_policy_failure.summary,
    /public-safe registered agent id/,
  );
});

const declaration = {validation_command: null, validation_command_argv: ["check"],
  validation_label: "focused smoke", validation_timeout_seconds: 5};
const success = {schema_version: "issue_fix_validation_command_v0", command_label: declaration.validation_label,
  exit_code: 0, passed: true, status: "passed", summary: "ok",
  stdout_captured: false, stderr_captured: false, local_path_captured: false};

test("initial receipt cannot substitute another declaration under the same label", () => {
  const stale = canonicalAuthoritySha256({...declaration, validation_command_argv: ["other"]});
  for (const revision of [undefined, 0]) {
    assert.throws(() => reduceTodoCompletionTransaction(request({
      todo: {...baseTodo, ...declaration, completion_validation_revision: revision},
      validation_receipt: {...success, validation_declaration_sha256: stale},
    })), /current validation declaration/);
  }
});

test("malformed revisions cannot fall back to legacy settlement", () => {
  for (const revision of [-1, "1", 0.1, null, Number.MAX_SAFE_INTEGER + 1]) {
    const todo = {...baseTodo, ...declaration, completion_validation_revision: revision};
    for (const validation_receipt of [null, success]) {
      assert.throws(() => reduceTodoCompletionTransaction(request({todo, validation_receipt})),
        /completion_validation_revision/);
    }
  }
});

for (const Store of [FileAuthorityStore, SqliteAuthorityStore]) {
  test(`${Store.name}: reopen rejects substituted proof and recovers exactly one completion`, async t => {
    const root = await mkdtemp(join(tmpdir(), "validation-receipt-"));
    const goal_id = "goal-proof", todo_id = "todo_proof", operation_id = "finish-proof";
    const reopen = () => {
      if (Store === SqliteAuthorityStore) closeAllSqliteAuthorityHandles();
      return new Store(root, goal_id);
    };
    t.after(async () => {
      if (Store === SqliteAuthorityStore) closeAllSqliteAuthorityHandles();
      await rm(root, {recursive: true, force: true});
    });
    const digest = canonicalAuthoritySha256(declaration);
    const projection = authorityProjectionFixture(goal_id, [{todo_id, role: "agent", claimed_by: "agent-a",
      text: "Verify the result", status: "open", done: false, archive_state: "active",
      completion_validation_required: true, completion_validation_sha256: digest,
      completion_validation_revision: 0}]);
    const seed = await reopen().commitAuthority({operation_id: "seed", expected_provider_revision: null,
      next_projection: projection, events: [], receipts: []});
    assert.equal(seed.status, "applied");
    const observe = async () => {
      const head = await reopen().loadAuthority();
      const scan = await reopen().scanCommitted(null, 4);
      assert.equal(head.status, "loaded");
      assert.equal(scan.status, "page");
      return {head, transactions: scan.transactions, receipt: await reopen().readReceipt(operation_id)};
    };
    const before = await observe();
    assert.deepEqual(before.head.head, projection);
    assert.deepEqual(before.receipt, {status: "missing"});
    const input: CoordinationTodoTerminalLifecycleInput = {
      goal_id, todo_id, command: "complete", expected_role: "agent", actor_agent_id: "agent-a",
      operation_identity: {kind: "explicit", operation_id}, registered_agents: ["agent-a"],
      lifecycle_grants: [], authority_reason: null, decision_outcome: null,
      lease_idempotency_key: null, lease_expected_version: null, allow_user_gate_auto_acquire: false,
      requested_no_followup: true, requested_completion_turn_key: "turn-proof",
      requested_completion_identity_source: "turn_settlement", linked_successor_todo_ids: [],
      successor_intents: [], note: null, evidence: null, reason: null, clear_claim: false,
      validation_declaration: declaration, validation_receipt: null, completion_policy_request: null,
      validation_source_provider_revision: before.head.provider_revision,
      dry_run: false, now: new Date("2026-09-07T07:00:00Z"),
    };
    const plan = await execute(reopen(), input);
    assert.equal(plan.status, "execute_validation", JSON.stringify(plan));
    assert.partialDeepStrictEqual(plan, {provider_revision: before.head.provider_revision,
      validation_effect: {validation_label: declaration.validation_label, validation_argv: ["check"]}});
    assert.deepEqual(await observe(), before);
    const proof = {...success, validation_declaration_sha256: digest};
    const stale = canonicalAuthoritySha256({...declaration, validation_timeout_seconds: 9});
    for (const invalid of [{...proof, validation_declaration_sha256: stale}, {...proof, command_label: "other"}]) {
      const rejected = await execute(reopen(), {...input, validation_receipt: invalid});
      assert.equal(rejected.status, "failed", JSON.stringify(rejected));
      assert.equal(rejected.reason_code, "invalid_todo_completion_transaction");
      assert.deepEqual(await observe(), before);
    }
    const commit = {...input, validation_receipt: proof};
    const accepted = await execute(reopen(), commit);
    assert.equal(accepted.status, "applied", JSON.stringify(accepted));
    const after = await observe();
    assert.deepEqual(after.transactions.map(row => row.operation_id), ["seed", operation_id]);
    assert.deepEqual(after.transactions[0], before.transactions[0]);
    assert.deepEqual(after.transactions[1].projection, after.head.head);
    assert.partialDeepStrictEqual(after.head.head.todos, [{todo_id, status: "done",
      completion_turn_key: "turn-proof", completion_validation_sha256: digest}]);
    assert.deepEqual(after.receipt, {status: "found", cursor: after.head.cursor,
      provider_revision: after.head.provider_revision, receipts: after.transactions[1].receipts});
    assert.equal(after.receipt.status, "found");
    assert.equal(after.receipt.receipts.length, 1);
    assert.partialDeepStrictEqual(after.receipt.receipts[0], {operation_id, goal_id, todo_id,
      command: "complete", result: {changed: true, validation_receipt: proof}});
    const replay = await execute(reopen(), commit);
    assert.equal(replay.status, "replayed");
    assert.equal(replay.changed, false);
    assert.deepEqual(replay.original_receipt, after.receipt.receipts[0]);
    assert.deepEqual(await observe(), after);
  });
}

function* receiptCases(): Generator<ValidationReceiptObservation> {
  const flags = [false, true];
  for (const revised of flags)
  for (const labelMatches of flags)
  for (const digest of ["missing", "matching", "different"] as const)
  for (const passed of flags) yield {revised, labelMatches, digest, passed};
}

test("all 24 receipt observations agree with allowed proofs and transaction outcomes", () => {
  const current = canonicalAuthoritySha256(declaration);
  const other = canonicalAuthoritySha256({...declaration, validation_timeout_seconds: 6});
  let count = 0;
  for (const o of receiptCases()) {
    const allowed = o.revised ? ["matching"] : ["matching", "missing"];
    const expected = !o.labelMatches ? "wrong_label" : !allowed.includes(o.digest) ? "wrong_digest"
      : o.passed ? "accept" : "failed";
    assert.equal(classifyValidationReceipt(o), expected, JSON.stringify(o));
    const reduce = () => reduceTodoCompletionTransaction(request({
      todo: {...baseTodo, ...declaration, completion_validation_revision: Number(o.revised)},
      validation_receipt: {
        ...success, command_label: o.labelMatches ? success.command_label : "another",
        passed: o.passed, exit_code: o.passed ? 0 : 1, status: o.passed ? "passed" : "failed",
        ...(o.digest === "missing" ? {} : {validation_declaration_sha256: o.digest === "matching" ? current : other}),
      },
    }));
    if (expected === "wrong_label") assert.throws(reduce, /command_label does not match/);
    else if (expected === "wrong_digest") assert.throws(reduce, /current validation declaration/);
    else if (expected === "failed") {
      const result = reduce();
      assert.equal(result.decision, "reject");
      assert.equal(result.failure.kind, "validation_failed");
    } else assert.equal(reduce().decision, "commit");
    count++;
  }
  assert.equal(count, 24);
});

test("Lean checks all 24 validation receipt decisions", t => {
  const model = readFileSync(new URL("../models/validation_receipt/ValidationReceipt.lean", import.meta.url), "utf8");
  const input = [model, "open ValidationReceipt"];
  for (const o of receiptCases()) {
    const fields = [o.revised, o.labelMatches, `.${o.digest}`, o.passed];
    input.push(`example : classify ⟨${fields.join(", ")}⟩ = .${classifyValidationReceipt(o)} := rfl`);
  }
  assert.equal(input.length - 2, 24);
  const check = spawnSync(process.env.LEAN_BIN ?? "lean", ["-DwarningAsError=true", "--stdin"],
    {input: input.join("\n") + "\n", encoding: "utf8"});
  if (check.error && "code" in check.error && check.error.code === "ENOENT") return t.skip("Lean is not installed");
  assert.ifError(check.error);
  assert.equal(check.status, 0, check.stdout + check.stderr);
  const theorems = [...model.matchAll(/^theorem (\w+)/gm)].map(match => match[1]);
  assert.equal(theorems.length, 10);
  assert.deepEqual(check.stdout.trim().split("\n"),
    theorems.map(name => `'ValidationReceipt.${name}' does not depend on any axioms`));
});
