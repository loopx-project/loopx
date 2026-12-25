import assert from "node:assert/strict";
import test from "node:test";
import {
  evaluateTodoSupervisionPlan,
  normalizeTodoSuperviseRecommendation,
  TODO_SUPERVISE_PLAN_SCHEMA_VERSION,
  TODO_SUPERVISE_RECOMMENDATION_SCHEMA_VERSION,
} from "../../loopx/control_plane/todos/supervise_plan.ts";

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
  assert.deepEqual(plan.agent_supervise_ids, ["todo_plain", "todo_delegate", "todo_bad_rec", "todo_nonrev_rec"]);
  assert.deepEqual(plan.hard_gate_hold_ids, ["todo_gate", "todo_scope_hold", "todo_malformed_scope", "todo_action_kind_hold"]);
  assert.deepEqual(plan.deferred_or_blocked_ids, ["todo_deferred", "todo_blocked"]);
  assert.equal(plan.open_count, 11);
  // Blocking items: todo_gate (user_gate), todo_direct (blocks live agent), todo_plain (agent resume_when).
  assert.equal(plan.blocking_count, 3);
  assert.deepEqual(plan.items.slice(0, 3).map(item => item.todo_id), ["todo_gate", "todo_direct", "todo_plain"]);
  assert.equal(plan.items.find(item => item.todo_id === "todo_delegate")?.blocking_downstream, false);
  assert.equal(plan.items.find(item => item.todo_id === "todo_deferred")?.eligible, false);
  assert.equal(plan.items.find(item => item.todo_id === "todo_blocked")?.eligible, false);
});

test("evaluateTodoSupervisionPlan rejects invalid request shapes", () => {
  assert.throws(() => evaluateTodoSupervisionPlan({ goal_id: "", todos: [] }));
  assert.throws(() => evaluateTodoSupervisionPlan({ goal_id: "g1", todos: "nope" }));
});
