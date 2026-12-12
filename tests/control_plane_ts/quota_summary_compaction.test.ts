import assert from "node:assert/strict";
import test from "node:test";

import {EffectRuntimeRequestError} from "../../loopx/control_plane/effect_runtime_errors.ts";
import {evaluateQuotaSummaryCompaction} from "../../loopx/control_plane/todos/quota_summary_compaction.ts";

test("compact_quota_todo_summary bounds lanes, truncates unicode text by code points, drops internal fields, and preserves frontier_deadline", () => {
  const emojiText = `${"🙂".repeat(185)} tail`;
  const result = evaluateQuotaSummaryCompaction({
    action: "compact_quota_todo_summary",
    completed_todo_chain_replan_threshold: 5,
    frontier_deadline: {kind: "resume_at", at: "2026-12-12T00:00:00Z"},
    summary: {
      advancement_frontier_revision_index: {todo_1: "rev1"},
      source_completeness: {complete: true},
      closure_intent: {done: false},
      monitor_due_items: [
        {todo_id: "m1", text: emojiText, note: "dropped"},
        {todo_id: "m2", text: "second monitor"},
      ],
      backlog_items: [
        {todo_id: "b1", text: "first"},
        {todo_id: "b2", text: "second"},
        {todo_id: "b3", text: "third"},
      ],
      claim_scope: {
        other_claimed: [
          {todo_id: "c1", text: "one", extra_secret: "drop"},
          {todo_id: "c2", text: "two"},
          {todo_id: "c3", text: "three"},
        ],
      },
      warning_box: {
        nested_items: [
          {todo_id: "w1", text: "w1"},
          {todo_id: "w2", text: "w2"},
          {todo_id: "w3", text: "w3"},
        ],
        tags: ["a", "b", "c"],
      },
      open_count: 5,
    },
  }).compact as Record<string, unknown>;

  assert.equal("advancement_frontier_revision_index" in result, false);
  assert.equal("source_completeness" in result, false);
  assert.equal("closure_intent" in result, false);
  assert.deepEqual(result.frontier_deadline, {kind: "resume_at", at: "2026-12-12T00:00:00Z"});

  const monitorDue = result.monitor_due_items as Array<Record<string, unknown>>;
  assert.equal(monitorDue.length, 1);
  assert.equal(monitorDue[0]!.note, undefined);
  assert.equal(Array.from(String(monitorDue[0]!.text)).length, 180);
  assert.equal(String(monitorDue[0]!.text).endsWith("..."), true);

  const backlog = result.backlog_items as Array<Record<string, unknown>>;
  assert.equal(backlog.length, 2);

  const claimScope = result.claim_scope as Record<string, Array<Record<string, unknown>>>;
  assert.equal(claimScope.other_claimed!.length, 2);
  assert.equal(claimScope.other_claimed![0]!.extra_secret, undefined);

  const warningBox = result.warning_box as Record<string, unknown[]>;
  assert.equal(warningBox.nested_items!.length, 2);
  assert.deepEqual(warningBox.tags, ["a", "b", "c"]);

  const compaction = result.payload_compaction as Record<string, unknown>;
  assert.equal(compaction.schema_version, "quota_todo_summary_payload_compaction_v0");
  assert.deepEqual(compaction.compacted_lanes, {
    monitor_due_items: {shown: 1, total: 2},
    backlog_items: {shown: 2, total: 3},
  });
});

test("compact_agent_lane_status_items compacts role summaries and replaces project_asset duplicates with references", () => {
  const result = evaluateQuotaSummaryCompaction({
    action: "compact_agent_lane_status_items",
    items: [
      {
        index: 0,
        user_todos: {
          schema_version: "todo_summary_v0",
          open: 4,
          items: [{todo_id: "u1", text: "Approve", extra: "drop"}, {todo_id: "u2", text: "Second"}],
          gate_open_items: [{todo_id: "g1", text: "Gate"}],
          hidden_lane: [{todo_id: "h1", text: "Hidden"}],
          work_counts: {open: 4},
          dropped_dict: {a: 1},
        },
        agent_todos: {
          schema_version: "todo_summary_v0",
          open: 2,
          items: [{todo_id: "a1", text: "Build"}],
        },
        project_asset_user_todos: {
          schema_version: "todo_summary_v0",
          source_section: "User Todo",
          open: 4,
          items: [{todo_id: "u1", text: "Duplicate"}],
        },
      },
    ],
  });

  const rows = result.items as Array<Record<string, Record<string, unknown>>>;
  assert.equal(rows.length, 1);
  const userTodos = rows[0]!.user_todos!;
  assert.equal((userTodos.items as unknown[]).length, 1);
  assert.equal("hidden_lane" in userTodos, false);
  assert.equal("dropped_dict" in userTodos, false);
  assert.deepEqual(userTodos.work_counts, {open: 4});
  assert.equal(
    (userTodos.payload_compaction as Record<string, unknown>).omitted_nonempty_lane_count,
    1,
  );

  const assetRef = rows[0]!.project_asset_user_todos!;
  assert.equal("items" in assetRef, false);
  assert.equal(
    (assetRef.payload_reference as Record<string, unknown>).canonical_path,
    "attention_queue.items[].user_todos",
  );

  const summary = result.agent_lane_todo_summary_compaction as Record<string, unknown>;
  assert.equal(summary.compacted_summary_count, 2);
  assert.equal(summary.project_asset_reference_count, 1);
});

test("unsupported action and invalid role fail closed with EffectRuntimeRequestError", () => {
  assert.throws(
    () => evaluateQuotaSummaryCompaction({action: "unknown_action"}),
    EffectRuntimeRequestError,
  );
  assert.throws(
    () =>
      evaluateQuotaSummaryCompaction({
        action: "compact_agent_lane_todo_summary",
        summary: {},
        role: "invalid_role",
      }),
    EffectRuntimeRequestError,
  );
});
