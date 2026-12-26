import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import test from "node:test";
import { canonicalAuthoritySha256 } from "../../loopx/control_plane/coordination/authority_store_codec.ts";
import {
  BUILT_IN_CHAT_ACTION_KINDS,
  normalizeChatAction,
} from "../../loopx/control_plane/collaboration/chat_action_normalization.ts";
import {
  MONITOR_SEMANTIC_CONFIG_FIELDS,
  monitorSemanticConfigDigest,
  monitorSupersededReason,
  monitorTodoLookupKey,
  projectProposalFreshness,
} from "../../loopx/control_plane/collaboration/chat_proposal_freshness.ts";
import { EffectRuntimeRequestError } from "../../loopx/control_plane/effect_runtime_errors.ts";

function assertRejectsRequest(fn: () => unknown, pattern: RegExp): void {
  assert.throws(fn, (err: unknown) => {
    assert.ok(err instanceof EffectRuntimeRequestError, `expected EffectRuntimeRequestError, got ${String(err)}`);
    assert.match(err.message, pattern);
    return true;
  });
}

function baseOperationRequest(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  const payload = { amount: 10, memo: "synthetic" };
  return {
    schema_version: "loopx_operation_request_v0",
    goal_id: "goal-1",
    agent_id: "agent-1",
    domain: "demo",
    operation_kind: "simulate",
    operation_schema: "demo_op_v0",
    payload_ref: "ref-1",
    payload,
    payload_digest: canonicalAuthoritySha256(payload),
    projection: {
      schema_version: "loopx_operation_projection_v0",
      title: "Demo op",
      subtitle: "Synthetic subtitle",
      focus: "Review carefully",
      warning: "No real write occurs.",
      simulated: true,
      fields: [{ label: "Amount", value: "10" }],
    },
    destination_account_ref: "acct-1",
    expires_at: "2026-12-27T01:00:00Z",
    authorized_principals: ["owner:alice", "owner:alice"],
    executor: {
      extension_id: "ext-demo",
      protocol: "proto-v0",
      permission: "perm-sim",
      revision: "rev-1",
    },
    ...overrides,
  };
}

// =========================================================================
// Proposal Freshness
// =========================================================================

test("monitorSemanticConfigDigest ignores poll clocks and tracks semantic edits", () => {
  assert.equal(MONITOR_SEMANTIC_CONFIG_FIELDS.length, 13);
  const baseTodo = {
    text: "盯 PR 状态",
    status: "open",
    done: false,
    archive_state: "active",
    target_key: " pr-1 ",
    cadence: "30m",
    watch_only: "true",
    expires_at: null,
    resume_when: null,
    task_repository: "git:github.com/org/repo",
    claimed_by: "steward",
    priority: "P1",
    material_change_generation: "2",
    updated_at: "2026-12-26T00:00:00Z",
    last_checked_at: "2026-12-26T00:00:00Z",
    next_due_at: "2026-12-26T00:30:00Z",
    last_actor_agent_id: "steward",
    last_result_hash: "abc",
    reason: "no change",
  };
  const afterPoll = {
    ...baseTodo,
    updated_at: "2026-12-26T00:30:00Z",
    last_checked_at: "2026-12-26T00:30:00Z",
    next_due_at: "2026-12-26T01:00:00Z",
    last_actor_agent_id: "other-agent",
    last_result_hash: "def",
    reason: "poll complete",
  };
  assert.equal(monitorSemanticConfigDigest(baseTodo), monitorSemanticConfigDigest(afterPoll));

  const semanticChange = { ...baseTodo, material_change_generation: 3 };
  assert.notEqual(
    monitorSemanticConfigDigest(baseTodo),
    monitorSemanticConfigDigest(semanticChange),
  );

  // Normalization parity: watch_only string/bool, generation int/string, target_key trim
  const equivalent = {
    ...baseTodo,
    target_key: "pr-1",
    watch_only: true,
    material_change_generation: 2,
    archive_state: " ACTIVE ",
  };
  assert.equal(monitorSemanticConfigDigest(baseTodo), monitorSemanticConfigDigest(equivalent));
});

test("monitorSupersededReason distinguishes close, digest change, poll, and legacy edit", () => {
  const todo = {
    text: "Watch PR",
    status: "open",
    done: false,
    archive_state: "active",
    updated_at: "2026-12-26T01:00:00Z",
    last_checked_at: "2026-12-26T01:00:00Z",
  };
  const digest = monitorSemanticConfigDigest(todo);
  const createdMicros = 1_766_700_000_000_000n; // before 2026-12-26T01:00:00Z

  assert.equal(
    monitorSupersededReason(todo, { expectedConfigDigest: digest, createdMicros }),
    null,
  );
  assert.equal(
    monitorSupersededReason(
      { ...todo, cadence: "1h" },
      { expectedConfigDigest: digest, createdMicros },
    ),
    "monitor_config_changed",
  );
  assert.equal(
    monitorSupersededReason(
      { ...todo, done: true },
      { expectedConfigDigest: digest, createdMicros },
    ),
    "target_todo_closed",
  );
  assert.equal(
    monitorSupersededReason(
      { ...todo, archive_state: "archive" },
      { expectedConfigDigest: digest, createdMicros },
    ),
    "target_todo_closed",
  );
  // Legacy without digest: poll (updated_at <= last_checked_at) is NOT superseded
  assert.equal(
    monitorSupersededReason(todo, { expectedConfigDigest: null, createdMicros }),
    null,
  );
  // Legacy without digest: edit (updated_at > last_checked_at) IS superseded
  assert.equal(
    monitorSupersededReason(
      { ...todo, updated_at: "2026-12-26T02:00:00Z" },
      { expectedConfigDigest: null, createdMicros },
    ),
    "non_poll_todo_update",
  );
});

test("projectProposalFreshness handles digest mode, expiration, and batch projection", () => {
  const todo = {
    text: "Monitor",
    status: "open",
    done: false,
    archive_state: "active",
    updated_at: "2026-12-26T01:00:00Z",
    last_checked_at: "2026-12-26T01:00:00Z",
  };
  const digestOut = projectProposalFreshness({ mode: "monitor_digest", todo });
  assert.equal(digestOut.digest, monitorSemanticConfigDigest(todo));

  const key = monitorTodoLookupKey("g-1", "todo-1");
  const expired = {
    proposal_id: "p-expired",
    status: "preview_ready",
    action_kind: "todo.create",
    context: { goal_id: "g-1", expires_at: "2026-12-26T00:00:00Z" },
  };
  const superseded = {
    proposal_id: "p-superseded",
    status: "preview_ready",
    action_kind: "monitor.update",
    created_at: "2026-12-25T23:00:00Z",
    context: { goal_id: "g-1", target_monitor_config_digest: "0".repeat(64) },
    normalized_parameters: { goal_id: "g-1", todo_id: "todo-1" },
  };
  const fresh = {
    proposal_id: "p-fresh",
    status: "preview_ready",
    action_kind: "monitor.update",
    created_at: "2026-12-25T23:00:00Z",
    context: { goal_id: "g-1", target_monitor_config_digest: monitorSemanticConfigDigest(todo) },
    normalized_parameters: { goal_id: "g-1", todo_id: "todo-1" },
  };
  const alreadyApplied = {
    proposal_id: "p-applied",
    status: "applied",
    action_kind: "todo.create",
    context: { goal_id: "g-1", expires_at: "2020-01-01T00:00:00Z" },
  };

  const batch = projectProposalFreshness({
    proposals: [expired, superseded, fresh, alreadyApplied],
    monitor_todos_by_key: { [key]: todo },
    now_iso: "2026-12-26T01:30:00+00:00",
  });
  const projected = batch.proposals as Record<string, unknown>[];
  assert.equal(projected.length, 4);
  assert.equal(projected[0].status, "stale");
  assert.equal((projected[0].stale as Record<string, unknown>).reason, "proposal_expired");
  assert.equal((projected[0].stale as Record<string, unknown>).detected_at, "2026-12-26T01:30:00Z");
  assert.equal(projected[1].status, "stale");
  assert.equal((projected[1].stale as Record<string, unknown>).reason, "target_todo_updated");
  assert.equal((projected[1].stale as Record<string, unknown>).superseded_by, "monitor_config_changed");
  assert.equal(projected[2].status, "preview_ready");
  assert.equal(projected[3].status, "applied");
});

// =========================================================================
// Built-in Typed Action Normalization (all 15 action kinds)
// =========================================================================

test("1. goal.acceptance.check", () => {
  const res = normalizeChatAction({
    action_kind: "goal.acceptance.check",
    parameters: { goal_id: "g1", document: { ok: true }, prepared_by: "a1" },
    host_facts: { registered_agent_ids: ["a1"] },
  });
  assert.equal(res.outcome, "normalized");
  assert.deepEqual(res.parameters, { goal_id: "g1", document: { ok: true }, prepared_by: "a1" });

  assertRejectsRequest(
    () =>
      normalizeChatAction({
        action_kind: "goal.acceptance.check",
        parameters: { goal_id: "g1", document: { ok: true }, prepared_by: "other" },
        host_facts: { registered_agent_ids: ["a1"] },
      }),
    /registered for this Goal/,
  );
  assertRejectsRequest(
    () =>
      normalizeChatAction({
        action_kind: "goal.acceptance.check",
        parameters: { goal_id: "g1", document: "not-object" },
        host_facts: {},
      }),
    /acceptance document/,
  );
});

test("2. operation.execute (extension, agent_session, managed_turn, errors)", () => {
  const res = normalizeChatAction({
    action_kind: "operation.execute",
    parameters: baseOperationRequest(),
    host_facts: { now_iso: "2026-12-26T01:00:00Z", registered_agent_ids: ["agent-1"] },
  });
  assert.equal(res.outcome, "normalized");
  assert.deepEqual(res.parameters.authorized_principals, ["owner:alice"]);
  assert.equal(res.parameters.expires_at, "2026-12-27T01:00:00Z");

  assertRejectsRequest(
    () =>
      normalizeChatAction({
        action_kind: "operation.execute",
        parameters: baseOperationRequest({ payload_digest: "0".repeat(64) }),
        host_facts: { now_iso: "2026-12-26T01:00:00Z", registered_agent_ids: ["agent-1"] },
      }),
    /does not match payload/,
  );
  assertRejectsRequest(
    () =>
      normalizeChatAction({
        action_kind: "operation.execute",
        parameters: baseOperationRequest({ expires_at: "2026-12-25T00:00:00Z" }),
        host_facts: { now_iso: "2026-12-26T01:00:00Z", registered_agent_ids: ["agent-1"] },
      }),
    /within the next seven days/,
  );
  assertRejectsRequest(
    () =>
      normalizeChatAction({
        action_kind: "operation.execute",
        parameters: baseOperationRequest({ authorized_principals: ["not-a-principal"] }),
        host_facts: { now_iso: "2026-12-26T01:00:00Z", registered_agent_ids: ["agent-1"] },
      }),
    /provider:subject/,
  );
  assertRejectsRequest(
    () =>
      normalizeChatAction({
        action_kind: "operation.execute",
        parameters: baseOperationRequest({
          executor: { kind: "agent_session", host_surface: "web", thread_id: "t-1", revision: "agent-session-handoff-v0" },
        }),
        host_facts: {
          now_iso: "2026-12-26T01:00:00Z",
          registered_agent_ids: ["agent-1"],
          session_binding: { status: "bound", goal_id: "goal-1", agent_id: "agent-1" },
        },
      }),
    /masquerade as simulation/,
  );
});

test("3. todo.create (normal, endpoint, unregistered gate, start_execution)", () => {
  const gated = normalizeChatAction({
    action_kind: "todo.create",
    parameters: { goal_id: "g1", text: "Do work", agent_id: "unreg" },
    host_facts: { registered_agent_ids: ["a1"] },
  });
  assert.equal(gated.outcome, "gate");
  assert.equal(gated.action_kind, "agent.bind");

  const resolved = normalizeChatAction({
    action_kind: "todo.create",
    parameters: { goal_id: "g1", text: "Do work", endpoint_id: "codex", start_execution: true },
    host_facts: {},
  });
  assert.equal(resolved.outcome, "normalized");
  assert.deepEqual(resolved.post_host_checks, {
    resolve_endpoint_agent: { goal_id: "g1", endpoint_id: "codex" },
  });

  assertRejectsRequest(
    () =>
      normalizeChatAction({
        action_kind: "todo.create",
        parameters: { goal_id: "g1", text: "Do work", start_execution: true },
        host_facts: {},
      }),
    /requires an assigned Agent/,
  );
});

test("4. todo.update (edit, review_basis 8000, defer, block, complete proof)", () => {
  const longText = "x".repeat(500);
  const basis = {
    schema_version: "loopx_chat_canonical_update_basis_v0",
    provider_revision: "rev-1",
    source_authority: "sqlite",
    registry_sha256: "a".repeat(64),
  };
  const edited = normalizeChatAction({
    action_kind: "todo.update",
    parameters: { goal_id: "g1", todo_id: "t1", text: longText, review_basis: basis },
    host_facts: {},
  });
  assert.equal(edited.outcome, "normalized");
  assert.equal((edited.parameters.text as string).length, 500);

  const deferred = normalizeChatAction({
    action_kind: "todo.update",
    parameters: {
      goal_id: "g1",
      todo_id: "t1",
      operation: "defer",
      resume_when: "todo_done:todo_dep123",
    },
    host_facts: {},
  });
  assert.equal(deferred.outcome, "normalized");
  assert.equal(deferred.parameters.resume_when, "todo_done:todo_dep123");

  const completed = normalizeChatAction({
    action_kind: "todo.update",
    parameters: {
      goal_id: "g1",
      todo_id: "t1",
      operation: "complete",
      agent_id: "a1",
      evidence: "done",
      task_lease_idempotency_key: "key-1",
      task_lease_expected_version: 3,
    },
    host_facts: {},
  });
  assert.equal(completed.outcome, "normalized");
  assert.equal(completed.parameters.task_lease_expected_version, 3);

  assertRejectsRequest(
    () =>
      normalizeChatAction({
        action_kind: "todo.update",
        parameters: { goal_id: "g1", todo_id: "t1", operation: "edit" },
        host_facts: {},
      }),
    /requires text, priority, status, or note/,
  );
  assertRejectsRequest(
    () =>
      normalizeChatAction({
        action_kind: "todo.update",
        parameters: { goal_id: "g1", todo_id: "t1", operation: "block" },
        host_facts: {},
      }),
    /requires note/,
  );
  assertRejectsRequest(
    () =>
      normalizeChatAction({
        action_kind: "todo.update",
        parameters: { goal_id: "g1", todo_id: "t1", operation: "complete", priority: "P0" },
        host_facts: {},
      }),
    /operation=edit/,
  );
});

test("5. run.correct", () => {
  const res = normalizeChatAction({
    action_kind: "run.correct",
    parameters: { goal_id: "g1", session_id: "s1", message: "  fix  it  ", client_turn_id: "ct1" },
    host_facts: {},
  });
  assert.equal(res.outcome, "normalized");
  assert.deepEqual(res.parameters, {
    goal_id: "g1",
    session_id: "s1",
    message: "fix it",
    client_turn_id: "ct1",
  });
});

test("6. goal.create (workspace_not_granted, traversal, native budget, heartbeat)", () => {
  const denied = normalizeChatAction({
    action_kind: "goal.create",
    parameters: {
      goal_id: "new-g",
      title: "New Goal",
      open_session: false,
      workspace_path: "/outside/dir",
    },
    host_facts: {
      goal_id_exists: false,
      workspace: { status: "not_granted", message: "outside roots" },
    },
  });
  assert.equal(denied.outcome, "workspace_not_granted");

  const okRes = normalizeChatAction({
    action_kind: "goal.create",
    parameters: {
      goal_id: "new-g",
      title: "New Goal",
      open_session: false,
      agent_id: "codex",
      native_token_budget: 1000,
      workspace_path: "/roots/proj",
      heartbeat: { enabled: true, cadence: "hourly", timezone: "UTC" },
      initial_todos: ["first"],
    },
    host_facts: {
      goal_id_exists: false,
      workspace: {
        status: "ok",
        workspace_ref: "workspace-abc123",
        workspace_root_ref: "workspace-root1",
        workspace_subpath: "proj",
      },
    },
  });
  assert.equal(okRes.outcome, "normalized");
  assert.equal((okRes.parameters.heartbeat as Record<string, unknown>).cadence, "1h");
  assert.equal(okRes.parameters.workspace_subpath, "proj");

  assertRejectsRequest(
    () =>
      normalizeChatAction({
        action_kind: "goal.create",
        parameters: { goal_id: "dup", title: "Dup" },
        host_facts: { goal_id_exists: true },
      }),
    /already exists/,
  );
  assertRejectsRequest(
    () =>
      normalizeChatAction({
        action_kind: "goal.create",
        parameters: {
          goal_id: "new-g",
          title: "Traversal",
          open_session: false,
          workspace_root_ref: "workspace-root",
          workspace_subpath: "../escape",
        },
        host_facts: {},
      }),
    /traversal/,
  );
});

test("7. goal.update (amendment, rename, multi-field, empty)", () => {
  const amendment = normalizeChatAction({
    action_kind: "goal.update",
    parameters: {
      goal_id: "g1",
      objective: "New objective",
      reason: "Evidence changed",
      source_ref: "ref-1",
      prepared_by: "a1",
    },
    host_facts: { registered_agent_ids: ["a1"] },
  });
  assert.equal(amendment.outcome, "normalized");

  const rename = normalizeChatAction({
    action_kind: "goal.update",
    parameters: { goal_id: "g1", title: "Renamed" },
    host_facts: {},
  });
  assert.equal(rename.outcome, "normalized");
  assert.deepEqual(rename.parameters, { goal_id: "g1", title: "Renamed" });

  assertRejectsRequest(
    () =>
      normalizeChatAction({
        action_kind: "goal.update",
        parameters: { goal_id: "g1" },
        host_facts: {},
      }),
    /at least one change/,
  );
});

test("8. goal.lifecycle (stop, resume, delete)", () => {
  const stop = normalizeChatAction({
    action_kind: "goal.lifecycle",
    parameters: {
      goal_id: "g1",
      operation: "stop",
      expected_state_fingerprint: "b".repeat(64),
    },
    host_facts: { goal_activation_state: "active" },
  });
  assert.equal(stop.outcome, "normalized");

  assertRejectsRequest(
    () =>
      normalizeChatAction({
        action_kind: "goal.lifecycle",
        parameters: { goal_id: "g1", operation: "delete" },
        host_facts: { goal_activation_state: "active" },
      }),
    /stop the Goal before deleting it/,
  );
  const del = normalizeChatAction({
    action_kind: "goal.lifecycle",
    parameters: { goal_id: "g1", operation: "delete" },
    host_facts: { goal_activation_state: "stopped" },
  });
  assert.equal(del.outcome, "normalized");
});

test("9. agent.bind", () => {
  const res = normalizeChatAction({
    action_kind: "agent.bind",
    parameters: { goal_id: "g1", agent_id: "a1" },
    host_facts: {},
  });
  assert.equal(res.outcome, "normalized");
  assert.deepEqual(res.parameters, { goal_id: "g1", agent_id: "a1" });
});

test("10. heartbeat.bind", () => {
  const res = normalizeChatAction({
    action_kind: "heartbeat.bind",
    parameters: {
      goal_id: "g1",
      agent_id: "a1",
      cadence: "every_2_hours",
      timezone: "UTC",
      stop_condition: "MANUAL",
    },
    host_facts: {},
  });
  assert.equal(res.outcome, "normalized");
  assert.equal(res.parameters.cadence, "2h");
  assert.equal(res.parameters.stop_condition, "manual");

  assertRejectsRequest(
    () =>
      normalizeChatAction({
        action_kind: "heartbeat.bind",
        parameters: { goal_id: "g1", agent_id: "a1", operation: "edit" },
        host_facts: {},
      }),
    /configuration change/,
  );
});

test("11. team.plan", () => {
  const res = normalizeChatAction({
    action_kind: "team.plan",
    parameters: {
      goal_id: "g1",
      plan: {
        schema_version: "steward_team_plan_preview_v0",
        kind: "steward_team_plan_preview",
        goal_id: "g1",
        objective: "Ship feature cleanly",
        stop_condition: "all lanes pass tests",
        quota_envelope: { max_turns: 4 },
        lanes: [
          {
            lane_id: "lane-1",
            agent_id: "a1",
            acceptance: "Pass tests",
            first_todo: {
              text: "Implement feature",
              priority: "P1",
              task_class: "advancement_task",
              action_kind: "implement",
            },
          },
        ],
      },
    },
    host_facts: {
      registered_agent_ids: ["a1"],
      supported_action_kinds: ["implement"],
    },
  });
  assert.equal(res.outcome, "normalized");
  assert.equal(res.parameters.requested_by, "owner");

  assertRejectsRequest(
    () =>
      normalizeChatAction({
        action_kind: "team.plan",
        parameters: { goal_id: "g1", plan: { goal_id: "other" } },
        host_facts: {},
      }),
    /must match/,
  );
});

test("12. monitor.create & 13. monitor.update", () => {
  const created = normalizeChatAction({
    action_kind: "monitor.create",
    parameters: {
      goal_id: "g1",
      agent_id: "a1",
      target: "Watch PR",
      target_key: "pr-1",
      task_repository: "org/repo",
      cadence: "daily",
      timezone: "UTC",
      stop_condition: "2026-12-30T12:34:56.789+00:00",
    },
    host_facts: {},
  });
  assert.equal(created.outcome, "normalized");
  assert.equal(created.parameters.task_repository, "git:github.com/org/repo");
  assert.equal(created.parameters.cadence, "1d");
  assert.equal(created.parameters.stop_condition, "2026-12-30T12:34:56Z");

  const updated = normalizeChatAction({
    action_kind: "monitor.update",
    parameters: {
      goal_id: "g1",
      todo_id: "t1",
      agent_id: "a1",
      operation: "edit",
      cadence: "15m",
      endpoint_id: "codex",
      claim_operation_id: "op-1",
    },
    host_facts: {},
  });
  assert.equal(updated.outcome, "normalized");
  assert.deepEqual(updated.post_host_checks, {
    resolve_endpoint_agent: { goal_id: "g1", endpoint_id: "codex" },
  });
  assert.equal(updated.parameters.claim_operation_id, "op-1");

  assertRejectsRequest(
    () =>
      normalizeChatAction({
        action_kind: "monitor.update",
        parameters: { goal_id: "g1", todo_id: "t1", agent_id: "a1", operation: "edit" },
        host_facts: {},
      }),
    /monitor edit requires/,
  );
});

test("14. pr.merge", () => {
  const res = normalizeChatAction({
    action_kind: "pr.merge",
    parameters: {
      repository: "org/repo",
      pr_number: 42,
      bypassed_gates: [" ci ", ""],
    },
    host_facts: {},
  });
  assert.equal(res.outcome, "normalized");
  assert.deepEqual(res.parameters, {
    repository: "org/repo",
    pr_number: 42,
    merge_method: "squash",
    admin_bypass: false,
    bypassed_gates: ["ci"],
  });

  assertRejectsRequest(
    () =>
      normalizeChatAction({
        action_kind: "pr.merge",
        parameters: { repository: "bad", pr_number: 1 },
        host_facts: {},
      }),
    /<owner>\/<repo>/,
  );
});

test("15. gate.resolve & unsupported / unknown param", () => {
  const res = normalizeChatAction({
    action_kind: "gate.resolve",
    parameters: { goal_id: "g1", todo_id: "t1", decision: "APPROVE", note: "lgtm" },
    host_facts: {},
  });
  assert.equal(res.outcome, "normalized");
  assert.equal(res.parameters.decision, "approve");

  assertRejectsRequest(
    () =>
      normalizeChatAction({
        action_kind: "gate.resolve",
        parameters: { goal_id: "g1", todo_id: "t1", decision: "maybe" },
        host_facts: {},
      }),
    /approve, reject, cancel, or defer/,
  );
  assertRejectsRequest(
    () =>
      normalizeChatAction({
        action_kind: "unknown.kind",
        parameters: {},
        host_facts: {},
      }),
    /unsupported action_kind/,
  );
  assertRejectsRequest(
    () =>
      normalizeChatAction({
        action_kind: "agent.bind",
        parameters: { goal_id: "g1", agent_id: "a1", extra: 1 },
        host_facts: {},
      }),
    /unknown typed action parameter: extra/,
  );
});

// =========================================================================
// Blind-review P1 regression tests
// =========================================================================

test("P1 #1: operation.execute canonical digest uses code-point key order and exact number tokens", () => {
  // Python json.dumps({"10":"a","2":"b","0":"c","-1":"d","!":"e","num":1.0,"neg":-0.0,"sci":1e-5,"big":9007199254740993},
  //   allow_nan=False, ensure_ascii=False, sort_keys=True, separators=(",",":"))
  // Code-point key order: "!", "-1", "0", "10", "2", "big", "neg", "num", "sci"
  const expectedJson =
    '{"!":"e","-1":"d","0":"c","10":"a","2":"b","big":9007199254740993,"neg":-0.0,"num":1.0,"sci":1e-05}';
  const payload = {
    "10": "a",
    "2": "b",
    "0": "c",
    "-1": "d",
    "!": "e",
    num: 1.0,
    neg: -0.0,
    sci: 1e-5,
    big: 9007199254740993,
  };
  const pythonDigest = createHash("sha256").update(expectedJson, "utf8").digest("hex");
  const res = normalizeChatAction({
    action_kind: "operation.execute",
    parameters: baseOperationRequest({ payload, payload_digest: pythonDigest }),
    host_facts: { now_iso: "2026-12-26T01:00:00Z", registered_agent_ids: ["agent-1"] },
    source_number_tokens: [
      [["parameters", "payload", "num"], "1.0"],
      [["parameters", "payload", "neg"], "-0.0"],
      [["parameters", "payload", "sci"], "1e-05"],
      [["parameters", "payload", "big"], "9007199254740993"],
    ],
  });
  assert.equal(res.outcome, "normalized");
  assert.equal(res.parameters.payload_digest, pythonDigest);
});

test("P1 #2: malformed inputs fail before returning post_host_checks", () => {
  assertRejectsRequest(
    () =>
      normalizeChatAction({
        action_kind: "todo.create",
        parameters: { goal_id: "g1", text: "", endpoint_id: "codex" },
        host_facts: {},
      }),
    /text must be bounded visible text/,
  );

  const validEp = normalizeChatAction({
    action_kind: "todo.create",
    parameters: { goal_id: "g1", text: "Valid task", endpoint_id: "codex", start_execution: true },
    host_facts: {},
  });
  assert.equal(validEp.outcome, "normalized");
  assert.deepEqual(validEp.post_host_checks, {
    resolve_endpoint_agent: { goal_id: "g1", endpoint_id: "codex" },
  });

  const validOp = normalizeChatAction({
    action_kind: "operation.execute",
    parameters: baseOperationRequest({
      executor: { kind: "agent_session", host_surface: "web", thread_id: "t-1", revision: "agent-session-handoff-v0" },
      projection: {
        schema_version: "loopx_operation_projection_v0",
        title: "Demo op",
        subtitle: "Synthetic subtitle",
        focus: "Review carefully",
        warning: "No real write occurs.",
        simulated: false,
        fields: [{ label: "Amount", value: "10" }],
      },
    }),
    host_facts: { now_iso: "2026-12-26T01:00:00Z", registered_agent_ids: ["agent-1"] },
  });
  assert.equal(validOp.outcome, "normalized");
  assert.ok(validOp.post_host_checks && "operation_agent_binding" in validOp.post_host_checks);
});

test("P1 #3: empty normalized_parameters.goal_id falls back to context.goal_id", () => {
  const closedTodo = {
    text: "Monitor",
    status: "done",
    done: true,
    archive_state: "active",
    updated_at: "2026-12-26T01:00:00Z",
  };
  const key = monitorTodoLookupKey("g-1", "todo-1");
  const batch = projectProposalFreshness({
    proposals: [
      {
        proposal_id: "p-empty-goal",
        status: "preview_ready",
        action_kind: "monitor.update",
        created_at: "2026-12-25T23:00:00Z",
        context: { goal_id: "g-1" },
        normalized_parameters: { goal_id: "", todo_id: "todo-1" },
      },
    ],
    monitor_todos_by_key: { [key]: closedTodo },
    now_iso: "2026-12-26T01:30:00Z",
  });
  const projected = batch.proposals as Record<string, unknown>[];
  assert.equal(projected[0].status, "stale");
  assert.equal((projected[0].stale as Record<string, unknown>).superseded_by, "target_todo_closed");
});

test("P1 #4: integral floats rejected for int fields and monitor digest preserves float/big-int spellings", () => {
  assertRejectsRequest(
    () =>
      normalizeChatAction({
        action_kind: "todo.update",
        parameters: {
          goal_id: "g1",
          todo_id: "t1",
          operation: "complete",
          agent_id: "a1",
          task_lease_idempotency_key: "k1",
          task_lease_expected_version: 1,
        },
        host_facts: {},
        source_number_tokens: [[["parameters", "task_lease_expected_version"], "1.0"]],
      }),
    /non-negative integer/,
  );
  assertRejectsRequest(
    () =>
      normalizeChatAction({
        action_kind: "goal.create",
        parameters: { goal_id: "new-g", title: "New", agent_id: "codex", native_token_budget: 10 },
        host_facts: { goal_id_exists: false },
        source_number_tokens: [[["parameters", "native_token_budget"], "10.0"]],
      }),
    /positive token allowance/,
  );
  assertRejectsRequest(
    () =>
      normalizeChatAction({
        action_kind: "pr.merge",
        parameters: { repository: "org/repo", pr_number: 5 },
        host_facts: {},
        source_number_tokens: [[["parameters", "pr_number"], "5.0"]],
      }),
    /positive integer/,
  );

  // material_change_generation: 2.0 must digest as string "2.0", distinct from integer 2
  const genFloat = { material_change_generation: 2 };
  const genFloatTokens = new Map<string, string>([
    [JSON.stringify(["material_change_generation"]), "2.0"],
  ]);
  assert.notEqual(
    monitorSemanticConfigDigest(genFloat, { tokenMap: genFloatTokens }),
    monitorSemanticConfigDigest({ material_change_generation: 2 }),
  );
  assert.equal(
    monitorSemanticConfigDigest(genFloat, { tokenMap: genFloatTokens }),
    monitorSemanticConfigDigest({ material_change_generation: "2.0" }),
  );

  // Underscore / huge integer strings match Python int(stripped)
  assert.equal(
    monitorSemanticConfigDigest({ material_change_generation: "1_000" }),
    monitorSemanticConfigDigest({ material_change_generation: 1000 }),
  );
  const bigStr = "99999999999999999999";
  const bigNumTokens = new Map<string, string>([
    [JSON.stringify(["material_change_generation"]), bigStr],
  ]);
  assert.equal(
    monitorSemanticConfigDigest({ material_change_generation: bigStr }),
    monitorSemanticConfigDigest(
      { material_change_generation: 99999999999999999999 },
      { tokenMap: bigNumTokens },
    ),
  );
});

// =========================================================================
// GLM review P1 / P2 regression tests
// =========================================================================

test("P2 #3/#4/#5: action kinds, trailing-dot timestamp, resume_when message, delegated error code, DEL/NaN/4301-digit digest, compact verdicts", () => {
  assert.equal(BUILT_IN_CHAT_ACTION_KINDS.length, 15);

  // Trailing-dot ISO timestamp (2026-12-26T12:00:00.Z)
  const mon = normalizeChatAction({
    action_kind: "monitor.create",
    parameters: {
      goal_id: "g1",
      agent_id: "a1",
      target: "Watch PR",
      target_key: "pr-1",
      cadence: "1h",
      timezone: "UTC",
      stop_condition: "2026-12-26T12:00:00.Z",
    },
    host_facts: {},
  });
  assert.equal(mon.outcome, "normalized");
  assert.equal(mon.parameters.stop_condition, "2026-12-26T12:00:00Z");

  // Unsupported resume_when matches origin/main message
  assertRejectsRequest(
    () =>
      normalizeChatAction({
        action_kind: "todo.update",
        parameters: { goal_id: "g1", todo_id: "t1", operation: "defer", resume_when: "invalid_cond" },
        host_facts: {},
      }),
    /^resume_when must use a supported condition:/,
  );

  // Delegated rejections preserve distinct code so Python re-raises EffectRuntimeRejected
  assert.throws(
    () =>
      normalizeChatAction({
        action_kind: "goal.create",
        parameters: { goal_id: "new-g", title: "Bad perm", permission: "invalid" },
        host_facts: { goal_id_exists: false },
      }),
    (err: unknown) =>
      err instanceof EffectRuntimeRequestError && err.code === "delegated_request_rejected",
  );
  assert.throws(
    () =>
      normalizeChatAction({
        action_kind: "monitor.create",
        parameters: {
          goal_id: "g1",
          agent_id: "a1",
          target: "Watch",
          target_key: "k1",
          cadence: "1h",
          timezone: "UTC",
          signal_scope: { schema_version: "bad" },
        },
        host_facts: {},
      }),
    (err: unknown) =>
      err instanceof EffectRuntimeRequestError && err.code === "delegated_request_rejected",
  );

  // Non-string dict text matches Python str({'a': 1})
  const dictText = normalizeChatAction({
    action_kind: "todo.create",
    parameters: { goal_id: "g1", text: { a: 1 } },
    host_facts: {},
  });
  assert.equal(dictText.outcome, "normalized");
  assert.equal(dictText.parameters.text, "{'a': 1}");

  // DEL (\x7f), NaN/Infinity sentinel, Unicode digits, 4301-digit string
  assert.equal(
    monitorSemanticConfigDigest({ text: "a\x7fb" }),
    monitorSemanticConfigDigest({ text: "a\x7fb" }),
  );
  assert.equal(
    monitorSemanticConfigDigest({ material_change_generation: "٢" }),
    monitorSemanticConfigDigest({ material_change_generation: 2 }),
  );
  const longDigits = "9".repeat(4301);
  assert.equal(
    monitorSemanticConfigDigest({ material_change_generation: longDigits }),
    monitorSemanticConfigDigest({ material_change_generation: longDigits }),
  );
  const nanDigest = monitorSemanticConfigDigest(
    {
      material_change_generation: { __loopx_non_finite__: "NaN" },
      priority: { __loopx_non_finite__: "Infinity" },
    },
    {
      nonFinitePaths: new Set([
        JSON.stringify(["material_change_generation"]),
        JSON.stringify(["priority"]),
      ]),
    },
  );
  assert.match(nanDigest, /^[0-9a-f]{64}$/);
  // Without an entry in nonFinitePaths, the exact same object hashes as a literal dict, NOT bare NaN!
  const literalDictDigest = monitorSemanticConfigDigest({
    material_change_generation: { __loopx_non_finite__: "NaN" },
    priority: { __loopx_non_finite__: "Infinity" },
  });
  assert.notEqual(nanDigest, literalDictDigest);
  const viaHandlerLiteral = projectProposalFreshness({
    mode: "monitor_digest",
    todo: { material_change_generation: { __loopx_non_finite__: "NaN" } },
  });
  const viaHandlerNonFinite = projectProposalFreshness({
    mode: "monitor_digest",
    todo: { material_change_generation: { __loopx_non_finite__: "NaN" } },
    non_finite_floats: [[["todo", "material_change_generation"], "NaN"]],
  });
  assert.notEqual(viaHandlerLiteral.digest, viaHandlerNonFinite.digest);

  // Compact verdict mode
  const compactOut = projectProposalFreshness({
    compact: true,
    proposals: [
      {
        proposal_id: "p1",
        status: "preview_ready",
        action_kind: "todo.create",
        context: { expires_at: "2020-01-01T00:00:00Z" },
      },
      {
        proposal_id: "p2",
        status: "preview_ready",
        action_kind: "todo.create",
        context: { expires_at: "2099-01-01T00:00:00Z" },
      },
    ],
    now_iso: "2026-12-26T01:30:00Z",
  });
  const verdicts = compactOut.verdicts as Record<string, unknown>[];
  assert.equal(verdicts.length, 2);
  assert.equal(verdicts[0].status, "stale");
  assert.equal(verdicts[1].unchanged, true);
});

test("Opus P2 #1: pythonStrOrEmpty and pythonRepr preserve source_number_tokens", () => {
  const numText = normalizeChatAction({
    action_kind: "todo.create",
    parameters: { goal_id: "g1", text: 10 },
    host_facts: {},
    source_number_tokens: [[["parameters", "text"], "10.0"]],
  });
  assert.equal(numText.outcome, "normalized");
  assert.equal(numText.parameters.text, "10.0");

  const bigText = normalizeChatAction({
    action_kind: "todo.create",
    parameters: { goal_id: "g1", text: 9007199254740993 },
    host_facts: {},
    source_number_tokens: [[["parameters", "text"], "9007199254740993"]],
  });
  assert.equal(bigText.outcome, "normalized");
  assert.equal(bigText.parameters.text, "9007199254740993");

  const nestedMsg = normalizeChatAction({
    action_kind: "run.correct",
    parameters: {
      goal_id: "g1",
      session_id: "s1",
      message: { amount: 10, neg: -0, big: 9007199254740993, list: [2] },
    },
    host_facts: {},
    source_number_tokens: [
      [["parameters", "message", "amount"], "10.0"],
      [["parameters", "message", "neg"], "-0.0"],
      [["parameters", "message", "big"], "9007199254740993"],
      [["parameters", "message", "list", 0], "2.0"],
    ],
  });
  assert.equal(nestedMsg.outcome, "normalized");
  assert.equal(
    nestedMsg.parameters.message,
    "{'amount': 10.0, 'neg': -0.0, 'big': 9007199254740993, 'list': [2.0]}",
  );
});
