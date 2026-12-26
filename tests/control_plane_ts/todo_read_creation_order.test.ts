import assert from "node:assert/strict";
import test from "node:test";

import {canonicalTodoReadItems} from "../../loopx/control_plane/todos/read_codec.ts";

const record = (todoId: string, createdAt?: unknown) => ({
  schema_version: "todo_domain_record_v0", todo_id: todoId, role: "agent", status: "open", done: false,
  text: `[P1] ${todoId}`, archive_state: "active", ...(createdAt === undefined ? {} : {created_at: createdAt}),
});

test("native Todos are positioned by creation instant, not by stored id order", () => {
  // Stored order is by id. 16:00+08:00 (08:00Z) was created before 09:00Z,
  // although it sorts after it as text.
  const items = canonicalTodoReadItems([
    record("todo_a", "2026-12-03T09:00:00Z"),
    record("todo_b", "2026-12-03T16:00:00+08:00"),
    record("todo_c"),
    record("todo_d", "2026-12-03T08:30:00Z"),
  ]);
  assert.deepEqual(items.map(item => [item.todo_id, item.index]), [
    ["todo_a", 3], ["todo_b", 1], ["todo_c", 4], ["todo_d", 2],
  ]);
});

test("creation instants keep microseconds within one millisecond", () => {
  const items = canonicalTodoReadItems([
    record("todo_a", "2026-12-03T16:48:27.000900+08:00"),
    record("todo_b", "2026-12-03T16:48:27.000100+08:00"),
    record("todo_c", "2026-12-03T16:48:27.000500"),
  ]);
  // A naive time is UTC, as in the Python Markdown projection: todo_c is
  // eight hours after the other two.
  assert.deepEqual(items.map(item => item.index), [2, 1, 3]);
});

test("invalid creation times sort last", () => {
  const items = canonicalTodoReadItems([record("todo_a", "not a time"), record("todo_b", "2026-12-03T09:00:00Z")]);
  assert.deepEqual(items.map(item => item.index), [2, 1]);
});

test("equal or missing creation times keep id order when the input is already sorted", () => {
  const items = canonicalTodoReadItems([record("todo_a", "2026-12-03T09:00:00Z"),
    record("todo_b", "2026-12-03T09:00:00Z"), record("todo_c"), record("todo_d")]);
  assert.deepEqual(items.map(item => item.index), [1, 2, 3, 4]);
});

test("equal, missing, and invalid creation times use the Markdown todo_id fallback", () => {
  // Input order is the reverse of todo_id. The same instant spelled with
  // another offset ties; whitespace, a non-string, and an unparseable value
  // are all unusable and sort last. Ties follow todo_id.
  const items = canonicalTodoReadItems([
    record("todo_f", 123),
    record("todo_e", "   "),
    record("todo_d", "not a time"),
    record("todo_c"),
    record("todo_b", "2026-12-03T17:00:00+08:00"),
    record("todo_a", "  2026-12-03T09:00:00Z  "),
  ]);
  assert.deepEqual(items.map(item => [item.todo_id, item.index]), [
    ["todo_f", 6], ["todo_e", 5], ["todo_d", 4], ["todo_c", 3], ["todo_b", 2], ["todo_a", 1],
  ]);
});
