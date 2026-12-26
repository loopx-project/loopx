import assert from "node:assert/strict";
import test from "node:test";
import {
  evaluateTodoSupervisionPlan,
  normalizeTodoSuperviseRecommendation,
  TODO_SUPERVISE_PLAN_SCHEMA_VERSION,
  TODO_SUPERVISE_RECOMMENDATION_SCHEMA_VERSION,
} from "../../loopx/control_plane/todos/supervise_plan.ts";
import { structureCanonicalTodo } from "../../loopx/control_plane/todos/read_codec.ts";
import { isBoundUserActionMetadataUpdate } from "../../loopx/control_plane/coordination/task_lease_proof.ts";
import type { CoordinationTodoUpdateInput } from "../../loopx/control_plane/coordination/todo_update_intent.ts";

test("normalizeTodoSuperviseRecommendation validates strict v0 schema and rejects unsafe/unknown fields", () => {
  assert.equal(normalizeTodoSuperviseRecommendation(null), null);
  assert.equal(normalizeTodoSuperviseRecommendation(undefined), null);
  assert.equal(normalizeTodoSuperviseRecommendation("   "), null);

  assert.deepEqual(
    normalizeTodoSuperviseRecommendation({
      action: "complete",
      reversible: true,
      summary: "Already verified in regression run",
      note: "Closing obsolete check",
    }),
    {
      schema_version: TODO_SUPERVISE_RECOMMENDATION_SCHEMA_VERSION,
      action: "complete",
      reversible: true,
      summary: "Already verified in regression run",
      note: "Closing obsolete check",
    },
  );

  // JSON string round-trip works for compact metadata.
  assert.equal(
    normalizeTodoSuperviseRecommendation(
      JSON.stringify({ action: "delegate", reversible: true, summary: "Review draft copy" }),
    )?.action,
    "delegate",
  );

  // Reject unknown fields, non-boolean reversible, invalid action, overlong summary, private paths.
  assert.throws(() => normalizeTodoSuperviseRecommendation({ action: "complete", reversible: true, summary: "ok", extra: 1 }));
  assert.throws(() => normalizeTodoSuperviseRecommendation({ action: "complete", reversible: "true", summary: "ok" }));
  assert.throws(() => normalizeTodoSuperviseRecommendation({ action: "merge", reversible: true, summary: "ok" }));
  assert.throws(() => normalizeTodoSuperviseRecommendation({ action: "complete", reversible: true, summary: "   " }));
  assert.throws(() => normalizeTodoSuperviseRecommendation({ action: "complete", reversible: true, summary: "x".repeat(241) }));
  assert.throws(() => normalizeTodoSuperviseRecommendation({ action: "complete", reversible: true, summary: "Check /home/alice/secret.txt" }));
  assert.throws(() => normalizeTodoSuperviseRecommendation({ action: "complete", reversible: true, summary: "Safe", note: "Read /Users/alice/key" }));
  assert.throws(() => normalizeTodoSuperviseRecommendation({ action: "complete", reversible: true, summary: "Check C:\\Users\\alice" }));
  assert.throws(() => normalizeTodoSuperviseRecommendation("{bad-json"));
});

test("evaluateTodoSupervisionPlan classifies all four lanes strictly fail-closed", () => {
  const plan = evaluateTodoSupervisionPlan({
    goal_id: "goal-supervise-1",
    todos: [
      {
        todo_id: "todo_direct",
        role: "user",
        status: "open",
        priority: "P2",
        title: "Close verified stale wording note",
        task_class: "user_action",
        supervise_recommendation: {
          schema_version: TODO_SUPERVISE_RECOMMENDATION_SCHEMA_VERSION,
          action: "complete",
          reversible: true,
          summary: "Confirmed redundant in current draft",
        },
        blocks: ["todo_agent_wait"],
      },
      {
        todo_id: "todo_delegate",
        role: "user",
        status: "open",
        priority: "P1",
        title: "Address review comment on retry helper",
        task_class: "user_action",
        supervise_recommendation: {
          schema_version: TODO_SUPERVISE_RECOMMENDATION_SCHEMA_VERSION,
          action: "delegate",
          reversible: true,
          summary: "Delegate bounded fix to worker",
        },
      },
      {
        todo_id: "todo_plain",
        role: "user",
        status: "open",
        priority: "P3",
        title: "Merge PR to main / deploy production notes",
        task_class: "user_action",
        decision_scope: { kind: "direction", granularity: "goal", scope_key: "docs" },
      },
      {
        todo_id: "todo_bad_rec",
        role: "user",
        status: "open",
        priority: "P4",
        title: "Task with malformed recommendation",
        task_class: "user_action",
        supervise_recommendation: { action: "complete", reversible: "yes", summary: "bad" },
      },
      {
        todo_id: "todo_missing_rev_rec",
        role: "user",
        status: "open",
        priority: "P4",
        title: "Task with recommendation missing reversible",
        task_class: "user_action",
        supervise_recommendation: { action: "complete", summary: "legacy bad row" },
      },
      {
        todo_id: "todo_req_scope_prod",
        role: "user",
        status: "open",
        priority: "P1",
        title: "Approve production rollout",
        task_class: "user_action",
        required_decision_scopes: [
          { kind: "production", granularity: "goal", scope_key: "release" },
        ],
      },
      {
        todo_id: "todo_req_scope_malformed",
        role: "user",
        status: "open",
        priority: "P2",
        title: "Task with malformed required_decision_scopes",
        task_class: "user_action",
        required_decision_scopes: ["bad-scope"],
      },
      {
        todo_id: "todo_req_scope_direction",
        role: "user",
        status: "open",
        priority: "P3",
        title: "Task with direction-only required_decision_scopes",
        task_class: "user_action",
        required_decision_scopes: [
          { kind: "direction", granularity: "goal", scope_key: "docs" },
        ],
      },
      {
        todo_id: "todo_nonrev_rec",
        role: "user",
        status: "open",
        priority: "P4",
        title: "Task with non-reversible recommendation",
        task_class: "user_action",
        supervise_recommendation: { action: "complete", reversible: false, summary: "needs owner" },
      },
      {
        todo_id: "todo_gate",
        role: "user",
        status: "open",
        priority: "P0",
        title: "Approve production release",
        task_class: " USER_GATE ",
        supervise_recommendation: { action: "complete", reversible: true, summary: "must STILL hold" },
      },
      {
        todo_id: "todo_scope_hold",
        role: "user",
        status: "open",
        priority: "P1",
        title: "Confirm write scope",
        task_class: "user_action",
        decision_scope: { kind: "write_scope", granularity: "action", scope_key: "repo" },
        supervise_recommendation: { action: "complete", reversible: true, summary: "must STILL hold" },
      },
      {
        todo_id: "todo_malformed_scope",
        role: "user",
        status: "open",
        priority: "P1",
        title: "Malformed scope",
        task_class: "user_action",
        decision_scope: "invalid-scope-token",
      },
      {
        todo_id: "todo_action_kind_hold",
        role: "user",
        status: "open",
        priority: "P2",
        title: "Grant credential",
        action_kind: "credential_setup",
      },
      {
        todo_id: "todo_deferred",
        role: "user",
        status: "deferred",
        priority: "P0",
        title: "Wait until Monday",
        task_class: "user_action",
        supervise_recommendation: { action: "complete", reversible: true, summary: "must NOT run while deferred" },
      },
      {
        todo_id: "todo_blocked",
        role: "user",
        status: "blocked",
        priority: "P0",
        title: "Blocked on upstream",
        task_class: "user_action",
      },
      {
        todo_id: "todo_done",
        role: "user",
        status: "done",
        priority: "P0",
        title: "Already completed",
      },
      {
        todo_id: "todo_archived",
        role: "user",
        status: "open",
        archive_state: "archived",
        priority: "P0",
        title: "Archived item",
      },
      {
        todo_id: "todo_superseded",
        role: "user",
        status: "open",
        superseded_by: "todo_direct",
        priority: "P0",
        title: "Superseded item",
      },
      {
        todo_id: "todo_agent_wait",
        role: "agent",
        status: "blocked",
        resume_when: "todo_done:todo_plain",
        title: "Wait for plain item",
      },
      {
        todo_id: "todo_agent_done",
        role: "agent",
        status: "done",
        blocked_by: ["todo_delegate"],
        title: "Already finished agent item",
      },
    ],
  });

  assert.equal(plan.schema_version, TODO_SUPERVISE_PLAN_SCHEMA_VERSION);
  assert.equal(plan.goal_id, "goal-supervise-1");
  assert.deepEqual(plan.direct_resolve_ids, ["todo_direct"]);
  assert.deepEqual(plan.agent_supervise_ids, ["todo_plain", "todo_delegate", "todo_req_scope_direction"]);
  assert.deepEqual(
    plan.hard_gate_hold_ids,
    [
      "todo_gate",
      "todo_req_scope_prod",
      "todo_scope_hold",
      "todo_malformed_scope",
      "todo_req_scope_malformed",
      "todo_action_kind_hold",
      "todo_bad_rec",
      "todo_missing_rev_rec",
      "todo_nonrev_rec",
    ],
  );
  assert.deepEqual(plan.deferred_or_blocked_ids, ["todo_deferred", "todo_blocked"]);
  assert.equal(plan.open_count, 15);
  // Blocking items: todo_gate (user_gate), todo_direct (blocks live agent), todo_plain (agent resume_when).
  assert.equal(plan.blocking_count, 3);
  assert.deepEqual(plan.items.slice(0, 3).map(item => item.todo_id), ["todo_gate", "todo_direct", "todo_plain"]);
  assert.equal(plan.items.find(item => item.todo_id === "todo_delegate")?.blocking_downstream, false);
  assert.equal(plan.items.find(item => item.todo_id === "todo_deferred")?.eligible, false);
  assert.equal(plan.items.find(item => item.todo_id === "todo_blocked")?.eligible, false);
  assert.equal(plan.items.find(item => item.todo_id === "todo_bad_rec")?.eligible, false);
  assert.equal(plan.items.find(item => item.todo_id === "todo_missing_rev_rec")?.eligible, false);
  assert.equal(plan.items.find(item => item.todo_id === "todo_req_scope_prod")?.lane, "hard_gate_hold");
  assert.equal(plan.items.find(item => item.todo_id === "todo_req_scope_prod")?.eligible, false);
  assert.equal(plan.items.find(item => item.todo_id === "todo_gate")?.task_class, "USER_GATE");
});

test("isBoundUserActionMetadataUpdate rejects lease-exempt supervise_recommendation writes (base parity)", () => {
  const userActionTodo = {
    todo_id: "todo_user_1",
    role: "user",
    task_class: "user_action",
    status: "open",
    claimed_by: null,
    bound_agent: "agent-a",
  };
  const makeInput = (actor: string, planningIntent: Record<string, unknown>): CoordinationTodoUpdateInput => ({
    goal_id: "goal-a",
    todo_id: "todo_user_1",
    actor_agent_id: actor,
    registered_agents: ["agent-a", "agent-b"],
    expected_role: "user",
    patch: {},
    clear_fields: [],
    planning_intent: planningIntent,
    now: new Date("2026-12-26T00:00:00Z"),
  } as unknown as CoordinationTodoUpdateInput);

  // Bound agent and non-bound registered agent are both denied lease-exempt supervise_recommendation writes.
  assert.equal(
    isBoundUserActionMetadataUpdate(userActionTodo, makeInput("agent-a", {
      supervise_recommendation: { action: "complete", reversible: true, summary: "Try bypass" },
    })),
    false,
  );
  assert.equal(
    isBoundUserActionMetadataUpdate(userActionTodo, makeInput("agent-b", {
      supervise_recommendation: { action: "complete", reversible: true, summary: "Try bypass" },
    })),
    false,
  );
  // Existing evidence-only metadata edit stays permitted for bound agent.
  assert.equal(
    isBoundUserActionMetadataUpdate(userActionTodo, makeInput("agent-a", {
      evidence: "https://example.com/check",
    })),
    true,
  );
  assert.equal(
    isBoundUserActionMetadataUpdate(userActionTodo, makeInput("agent-b", {
      evidence: "https://example.com/check",
    })),
    false,
  );
});

test("evaluateTodoSupervisionPlan rejects invalid request shapes", () => {
  assert.throws(() => evaluateTodoSupervisionPlan({ goal_id: "", todos: [] }));
  assert.throws(() => evaluateTodoSupervisionPlan({ goal_id: "g1", todos: "nope" }));
  assert.throws(() => evaluateTodoSupervisionPlan({ goal_id: "g1", todos: [], source_open_count: -1 }));
  assert.throws(() => evaluateTodoSupervisionPlan({ goal_id: "g1", todos: [], source_total_count: "5" }));
  assert.throws(() => evaluateTodoSupervisionPlan({ goal_id: "g1", todos: [], source_truncated: "yes" }));
});

test("evaluateTodoSupervisionPlan holds explicit user_action todos with irreversible action_kind hints", () => {
  const irreversibleKinds = [
    "merge_pr",
    "publish_release",
    "release_tag",
    "deploy_prod",
    "send_notification",
    "delete_records",
  ];
  const todos = irreversibleKinds.map((actionKind, idx) => ({
    todo_id: `todo_irrev_${idx}`,
    role: "user",
    status: "open",
    priority: "P1",
    title: `Routine step ${idx}`,
    task_class: "user_action",
    action_kind: actionKind,
    supervise_recommendation: {
      schema_version: TODO_SUPERVISE_RECOMMENDATION_SCHEMA_VERSION,
      action: "complete",
      reversible: true,
      summary: "Attempted auto-complete must be held",
    },
  }));
  const plan = evaluateTodoSupervisionPlan({ goal_id: "goal-irrev", todos });
  assert.deepEqual(plan.direct_resolve_ids, []);
  assert.deepEqual(plan.agent_supervise_ids, []);
  assert.deepEqual(plan.deferred_or_blocked_ids, []);
  assert.deepEqual(
    plan.hard_gate_hold_ids,
    irreversibleKinds.map((_, idx) => `todo_irrev_${idx}`),
  );
  assert.equal(plan.items.every(item => item.lane === "hard_gate_hold" && !item.eligible), true);
  assert.equal(plan.total, irreversibleKinds.length);
  assert.equal(plan.truncated, false);
});

test("evaluateTodoSupervisionPlan preserves source total and truncated counts when list is capped", () => {
  const plan = evaluateTodoSupervisionPlan({
    goal_id: "goal-paged",
    todos: [
      { todo_id: "todo_1", role: "user", status: "open", title: "Item 1", task_class: "user_action" },
      { todo_id: "todo_2", role: "user", status: "open", title: "Item 2", task_class: "user_action" },
    ],
    source_open_count: 520,
    source_total_count: 535,
    source_truncated: true,
  });
  assert.equal(plan.items.length, 2);
  assert.equal(plan.open_count, 520);
  assert.equal(plan.total, 535);
  assert.equal(plan.truncated, true);
});

test("structureCanonicalTodo deletes malformed, blank, and null supervise_recommendation values", () => {
  const malformedInputs: unknown[] = [
    { action: "complete", reversible: true, summary: "Leak /home/alice/secret.txt" },
    { action: "complete", reversible: true, summary: "ok", internal_debug: "secret" },
    { action: "complete", reversible: "yes", summary: "bad bool" },
    "{invalid-json",
    "   ",
    null,
  ];
  for (const [idx, badRec] of malformedInputs.entries()) {
    const projected = structureCanonicalTodo(
      {
        todo_id: `todo_bad_${idx}`,
        role: "user",
        status: "open",
        text: "Check projection safety",
        supervise_recommendation: badRec,
      },
      "user",
      "User Todo",
      500,
      false,
    );
    assert.equal(
      Object.hasOwn(projected, "supervise_recommendation"),
      false,
      `Expected malformed supervise_recommendation #${idx} to be deleted`,
    );
  }
});
