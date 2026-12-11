import assert from "node:assert/strict";
import test from "node:test";

import {EffectRuntimeRequestError} from "../../loopx/control_plane/effect_runtime_errors.ts";
import {evaluateTodoSummarySemantics} from "../../loopx/control_plane/todos/summary_semantics_policy.ts";

test("monitor_writeback_contract and select_monitor_lane gate disabled writeback and sort deterministically", () => {
  const disabled = evaluateTodoSummarySemantics({
    action: "monitor_writeback_contract",
    monitor_writeback: {supported: false, source: "  readonly_mirror "},
  });
  assert.deepEqual(disabled.contract, {supported: false, source: "readonly_mirror"});

  const blocked = evaluateTodoSummarySemantics({
    action: "select_monitor_lane",
    monitor_writeback: {supported: false},
    has_agent_scope: false,
    use_projected: true,
    projected_rows: [
      {
        ordinal: 0,
        actionable: true,
        task_class: "continuous_monitor",
        allows_agent: true,
        is_due: true,
        sort_key: [1, 0],
      },
    ],
    fallback_open_rows: [],
    predicate: "due",
    sort_items: true,
  });
  assert.deepEqual(blocked.ordinals, []);

  const ordered = evaluateTodoSummarySemantics({
    action: "select_monitor_lane",
    monitor_writeback: null,
    has_agent_scope: true,
    use_projected: true,
    projected_rows: [
      {
        ordinal: 0,
        actionable: true,
        task_class: "continuous_monitor",
        allows_agent: true,
        is_due: true,
        sort_key: [2, 1],
      },
      {
        ordinal: 1,
        actionable: true,
        task_class: "continuous_monitor",
        allows_agent: false,
        is_due: true,
        sort_key: [0, 0],
      },
      {
        ordinal: 2,
        actionable: true,
        task_class: "continuous_monitor",
        allows_agent: true,
        is_due: true,
        sort_key: [1, 0],
      },
    ],
    fallback_open_rows: [],
    predicate: "due",
    sort_items: true,
  });
  assert.deepEqual(ordered.ordinals, [2, 0]);
});

test("open_task_counts validates work_counts envelope and projects legacy rows via summary_lanes", () => {
  const legacy = evaluateTodoSummarySemantics({
    action: "open_task_counts",
    work_counts: null,
    legacy_rows: [
      {identity: "todo_1", actionable: true, task_class: "advancement_task"},
      {identity: "todo_2", actionable: true, task_class: "continuous_monitor"},
    ],
    source_open_count: 3,
    agent_id: "agent-a",
  });
  assert.deepEqual(legacy, {
    open: 3,
    advancement: 1,
    monitor: 1,
    hidden: 1,
    complete: false,
  });

  assert.throws(
    () =>
      evaluateTodoSummarySemantics({
        action: "open_task_counts",
        work_counts: {
          schema_version: "todo_work_counts_v0",
          agent_id: "other-agent",
          complete: true,
          open: 1,
          advancement: 1,
          monitor: 0,
          hidden: 0,
        },
        agent_id: "agent-a",
      }),
    /invalid or differently scoped Todo work counts/,
  );

  assert.throws(
    () =>
      evaluateTodoSummarySemantics({
        action: "open_task_counts",
        work_counts: {
          schema_version: "todo_work_counts_v0",
          agent_id: "agent-a",
          complete: true,
          open: 1,
          advancement: 1,
          monitor: 0,
          hidden: 1,
        },
        agent_id: "agent-a",
      }),
    /inconsistent Todo work count envelope/,
  );
});

test("monitor_count rejects boolean projected_count and has_only_future_scoped_monitor_work detects advancement conflicts", () => {
  const count = evaluateTodoSummarySemantics({
    action: "monitor_count",
    kind: "due",
    monitor_writeback: null,
    has_agent_scope: false,
    projected_count: true,
    has_monitor_open_items: false,
    monitor_open_rows: [],
    fallback_items_count: 3,
    use_projected: false,
    projected_rows: [],
    fallback_open_rows: [],
  });
  assert.equal(count.count, 3);

  const conflict = evaluateTodoSummarySemantics({
    action: "has_only_future_scoped_monitor_work",
    has_agent_scope: true,
    has_monitor_item: true,
    counts_complete: true,
    advancement_count: 0,
    monitor_due_count: 0,
    monitor_schedule_gap_count: 0,
    claimed_advancement_count: 0,
    conflict_rows: [
      {ordinal: 0, actionable: true, task_class: "advancement_task", allows_agent: true},
    ],
  });
  assert.equal(conflict.only_future_scoped_monitor_work, false);
});

test("evaluateTodoSummarySemantics rejects unsupported actions", () => {
  assert.throws(
    () => evaluateTodoSummarySemantics({action: "unknown_action"}),
    EffectRuntimeRequestError,
  );
});
