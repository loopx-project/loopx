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
