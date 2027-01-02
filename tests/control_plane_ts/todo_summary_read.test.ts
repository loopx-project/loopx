import assert from "node:assert/strict";
import test from "node:test";
import {readTodoSummary} from "../../loopx/control_plane/todos/summary_read.ts";

const monitor = {
  actionable: true, allowed: true, task_class: "continuous_monitor", identity: "one",
  watch_only: false, due_at: 100, expires_at: null, sort: [2, 0],
};
const summary = {
  agent_id: "member", now: 100, source_open_count: 1, claimed_advancement: false,
  rows: [monitor], lanes: {monitor_open_items: [0]}, writeback: true,
};

test("the same clock drives due, expired, gap and both partitions", () => {
  const result = readTodoSummary({...summary, source_open_count: 5, rows: [
    monitor, {...monitor, identity: "two", expires_at: 100},
    {...monitor, identity: "three", watch_only: true, sort: [1, 2]},
    {...monitor, identity: "four", due_at: null},
    {...monitor, identity: "five", watch_only: true, due_at: null},
  ], lanes: {monitor_open_items: [0, 1, 2, 3, 4]}});
  assert.deepEqual(result.due, [2, 0]);
  assert.deepEqual(result.watch_due, [2]);
  assert.deepEqual(result.ordinary_due, [0]);
  assert.deepEqual(result.gaps, [3]);
  assert.equal(result.future_only, false);
  assert.equal(readTodoSummary({...summary, now: 99}).future_only, true);
  assert.equal(readTodoSummary({...summary, now: 99, source_open_count: 2}).future_only, false);
});

test("explicit due partitions recheck both the schedule and watch-only role at read time", () => {
  const rows = [
    {...monitor, expires_at: 100},
    {...monitor, identity: "watch", watch_only: true},
    {...monitor, identity: "future", due_at: 101},
    {...monitor, identity: "ordinary"},
    {...monitor, identity: "expired-watch", watch_only: true, expires_at: 100},
    {...monitor, identity: "unscheduled", watch_only: true, due_at: null},
  ];
  // The two partitions are independently capped. A valid ordinary candidate
  // need not appear in the single displayed due slot.
  const lanes = {
    monitor_open_items: [0, 1, 2, 3, 4, 5], monitor_due_items: [1],
    watch_only_monitor_due_items: [4, 3, 1, 5], non_watch_only_monitor_due_items: [0, 1, 2, 3],
  };
  const result = readTodoSummary({...summary, source_open_count: rows.length, rows, lanes});
  assert.deepEqual(result.due, [1]);
  assert.deepEqual(result.watch_due, [1]);
  assert.deepEqual(result.ordinary_due, [3]);
  assert.deepEqual(result.monitors, [1, 2, 3, 5]);
  assert.equal(result.next_change, 101);
  const empty = readTodoSummary({...summary, rows, lanes: {...lanes, watch_only_monitor_due_items: []}});
  assert.deepEqual(empty.watch_due, []);
});

test("a stale due count does not open the next monitor's poll window", () => {
  const input = {...summary, source_open_count: 2, due_count: 1,
    rows: [{...monitor, expires_at: 101}, {...monitor, identity: "later", due_at: 200}],
    lanes: {monitor_open_items: [0, 1], monitor_due_items: [0]}};
  assert.equal(readTodoSummary(input).future_only, false);
  const expired = readTodoSummary({...input, now: 101});
  assert.deepEqual(expired.monitors, [1]);
  assert.deepEqual(expired.due, []);
  assert.equal((expired.counts as Record<string, unknown>).monitor_due, 1);
  assert.equal(expired.future_only, true);
  assert.equal(expired.next_change, 200);
  const ready = readTodoSummary({...input, now: 200});
  assert.equal(ready.future_only, false);
  assert.deepEqual(ready.due, []); // never widen the selected display lane
  assert.deepEqual(ready.poll_candidates, [1]);
});

test("scope applies to every fallback and the first executable item", () => {
  const job = {...monitor, task_class: "advancement_task"};
  const result = readTodoSummary({...summary, rows: [
    {...monitor, allowed: false}, {...job, allowed: false}, job,
  ], lanes: {monitor_open_items: [0], monitor_due_items: [0],
    watch_only_monitor_due_items: [0], first_executable_items: [1, 2]}});
  assert.deepEqual(result.monitors, []);
  assert.deepEqual(result.due, []);
  assert.deepEqual(result.watch_due, []);
  assert.deepEqual(result.first, [2]);
  assert.equal(result.scoped_watch, false);
});

test("invalid identities, incomplete counts and bad coordinates do not manufacture work", () => {
  const counts = {schema_version: "todo_work_counts_v0", complete: true, open: 1,
    monitor: 1, advancement: 0, hidden: 0, agent_id: "member"};
  assert.throws(() => readTodoSummary({...summary, work_counts: {...counts, agent_id: "peer"}}));
  assert.throws(() => readTodoSummary({...summary, work_counts: {...counts, open: true}}));
  assert.throws(() => readTodoSummary({...summary, lanes: {monitor_open_items: [-1]}}));
  assert.deepEqual(readTodoSummary({...summary, writeback: false}).due, []);
  const sliced = readTodoSummary({...summary, work_counts: counts, due_count: 1,
    lanes: {monitor_due_items: []}});
  assert.deepEqual(sliced.due, []);
  assert.equal((sliced.counts as Record<string, unknown>).monitor_due, 1);
});
