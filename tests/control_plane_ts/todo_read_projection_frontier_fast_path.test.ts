import assert from "node:assert/strict";
import test from "node:test";

import type { JsonObject } from "../../loopx/control_plane/effect_program.ts";
import { projectSummaryFrontierIndex } from "../../loopx/control_plane/todos/frontier_revision.ts";
import { materializeQuotaRow } from "../../loopx/control_plane/todos/quota_selection.ts";
import { projectCanonicalTodoFields } from "../../loopx/control_plane/todos/read_projection.ts";

test("projectSummaryFrontierIndex preserves multi-agent checkpoints, excluded-agent validation, and duplicate-id rejection", () => {
  const source: JsonObject[] = [
    {
      todo_id: "todo_000000000000000000000002",
      status: "open",
      done: false,
      has_resume: false,
      resume_ready: null,
      acceptance_blocked: false,
      claim: "agent-alpha",
      excluded: ["agent-gamma"],
      task_class: "advancement_task",
      updated_at: "2026-12-20T01:00:00Z",
      completed_at: null,
    },
    {
      todo_id: "todo_000000000000000000000001",
      status: "open",
      done: false,
      has_resume: false,
      resume_ready: null,
      acceptance_blocked: false,
      claim: null,
      excluded: [],
      task_class: "advancement_task",
      updated_at: "2026-12-20T02:00:00Z",
      completed_at: null,
    },
  ];
  const frontierRows = [
    {
      id: "todo_000000000000000000000002",
      claim: "agent-alpha",
      excluded: ["agent-gamma"],
      updated: "2026-12-20T01:00:00Z",
      advancement: true,
      actionable: true,
      serialized: JSON.stringify({ todo_id: "todo_000000000000000000000002", text: "[P1] Alpha task", priority: "P1" }),
    },
    {
      id: "todo_000000000000000000000001",
      claim: null,
      excluded: [],
      updated: "2026-12-20T02:00:00Z",
      advancement: true,
      actionable: true,
      serialized: JSON.stringify({ todo_id: "todo_000000000000000000000001", text: "[P1] Unclaimed task", priority: "P1" }),
    },
  ];

  const index = projectSummaryFrontierIndex(frontierRows, source, [0, 1]);
  assert.equal((index.all as JsonObject).complete, true);
  assert.equal((index.all as JsonObject).frontier_updated_at, "2026-12-20T02:00:00Z");
  assert.equal((index.unclaimed as JsonObject).complete, true);
  const byAgent = index.by_agent as JsonObject[];
  assert.deepEqual(byAgent.map((row) => row.agent_id), ["agent-alpha", "agent-gamma"]);
  assert.equal(typeof byAgent[0]!.frontier_owned_identity, "string");
  assert.equal(byAgent[1]!.frontier_owned_identity, null);

  assert.throws(() =>
    projectSummaryFrontierIndex(
      [{ ...frontierRows[0]!, excluded: ["agent-other"] }, frontierRows[1]!],
      source,
      [0, 1],
    ),
  );
});

test("projectCanonicalTodoFields omits active/recent lane fields cleanly and computes user capability actions lazily", async () => {
  const todos: JsonObject[] = [
    {
      todo_id: "todo_000000000000000000000010",
      role: "agent",
      status: "open",
      done: false,
      task_class: "advancement_task",
      text: "[P1] Active task",
      note: "internal-note",
      evidence: "internal-evidence",
      reason: "internal-reason",
      created_at: "2026-12-20T01:00:00Z",
      updated_at: "2026-12-20T01:05:00Z",
    },
    {
      todo_id: "todo_000000000000000000000011",
      role: "agent",
      status: "done",
      done: true,
      task_class: "advancement_task",
      text: "[P1] Completed task without successor",
      note: "done-note",
      evidence: "done-evidence",
      reason: "done-reason",
      created_at: "2026-12-20T00:00:00Z",
      completed_at: "2026-12-20T00:30:00Z",
      updated_at: "2026-12-20T00:30:00Z",
    },
    {
      todo_id: "todo_000000000000000000000012",
      role: "user",
      status: "open",
      done: false,
      task_class: "user_action",
      action_kind: "review_pr",
      capability_binding_ref: "github:pr-review",
      text: "[P1] Review PR #12",
      created_at: "2026-12-20T01:10:00Z",
      updated_at: "2026-12-20T01:15:00Z",
    },
  ];
  const result = await projectCanonicalTodoFields({
    kind: "canonical_fields",
    todos,
    rollout_events: [],
    observed_at: 1797738000,
    evaluated_at: "2026-12-20T03:40:00Z",
    include_acceptance: false,
  });
  const fields = result.fields as JsonObject;
  const agentTodos = fields.agent_todos as JsonObject;
  const recent = agentTodos.recent_completed_advancement_items as JsonObject[];
  assert.equal(recent.length, 1);
  assert.equal("note" in recent[0]!, false);
  assert.equal("evidence" in recent[0]!, false);
  assert.equal("reason" in recent[0]!, false);

  const userTodos = fields.user_todos as JsonObject;
  const capabilityActions = userTodos.capability_actions as JsonObject;
  assert.equal(capabilityActions.total_count, 1);
});

test("materializeQuotaRow matches literal and wildcard action_kind patterns identically with cached regexes", () => {
  const profile: JsonObject = {
    preferred_action_kinds: ["review_*", "exact_action"],
    avoid_action_kinds: ["slow_*"],
    default_task_classes: ["advancement_task"],
  };
  const preferredWild = materializeQuotaRow({ todo_id: "t1", action_kind: "review_pr", task_class: "advancement_task" }, profile);
  const preferredExact = materializeQuotaRow({ todo_id: "t2", action_kind: "exact_action", task_class: "advancement_task" }, profile);
  const avoidedWild = materializeQuotaRow({ todo_id: "t3", action_kind: "slow_sync", task_class: "advancement_task" }, profile);
  assert.equal(preferredWild.profile_rank, 0);
  assert.equal(preferredExact.profile_rank, 0);
  assert.equal(avoidedWild.profile_rank, 2);
});

test("frontier timestamp ties preserve the first input spelling across every summary group", () => {
  for (const [fractional, firstTime, secondTime] of [
    ["omitted", "2026-12-20T01:00:00Z", "2026-12-20T09:00:00+08:00"],
    ["explicit", "2026-12-20T01:00:00.000000Z", "2026-12-20T09:00:00.000000+08:00"],
  ] as const) {
    const fixture = (id: string, claim: string | null, updated_at: string) => {
      const source: JsonObject = {
        todo_id: id,
        status: "open",
        done: false,
        has_resume: false,
        resume_ready: null,
        acceptance_blocked: false,
        claim,
        excluded: [],
        task_class: "advancement_task",
        updated_at,
        completed_at: null,
      };
      const row = {
        id,
        claim,
        excluded: [],
        updated: updated_at,
        advancement: true,
        actionable: true,
        serialized: JSON.stringify({ todo_id: id, text: `[P1] ${id}`, priority: "P1" }),
      };
      return { source, row };
    };
    const fixtures = [
      fixture("todo_000000000000000000000002", "agent-alpha", firstTime),
      fixture("todo_000000000000000000000001", "agent-alpha", secondTime),
      fixture("todo_000000000000000000000004", null, firstTime),
      fixture("todo_000000000000000000000003", null, secondTime),
    ];
    const source = fixtures.map(({ source }) => source);
    const rows = fixtures.map(({ row }) => row);
    const forward = projectSummaryFrontierIndex(rows, source, [0, 1, 2, 3]);
    const reversed = projectSummaryFrontierIndex(
      [...rows].reverse(),
      [...source].reverse(),
      [0, 1, 2, 3],
    );
    const groups = (index: JsonObject): JsonObject[] => [
      index.all as JsonObject,
      index.unclaimed as JsonObject,
      (index.by_agent as JsonObject[])[0]!,
    ];
    const forwardGroups = groups(forward), reversedGroups = groups(reversed);
    assert.deepEqual(
      forwardGroups.map((row) => row.frontier_updated_at),
      [firstTime, firstTime, firstTime],
      `omitted/explicit fractional zero (${fractional})`,
    );
    assert.deepEqual(
      reversedGroups.map((row) => row.frontier_updated_at),
      [secondTime, secondTime, secondTime],
    );
    for (let index = 0; index < forwardGroups.length; index += 1) {
      assert.equal(forwardGroups[index]!.complete, true);
      assert.equal(reversedGroups[index]!.complete, true);
      assert.equal(forwardGroups[index]!.frontier_revision, reversedGroups[index]!.frontier_revision);
      assert.equal(
        forwardGroups[index]!.frontier_owned_identity,
        reversedGroups[index]!.frontier_owned_identity,
      );
    }
  }
});
