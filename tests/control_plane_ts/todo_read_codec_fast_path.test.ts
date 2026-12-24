import assert from "node:assert/strict";
import test from "node:test";

import {
  canonicalTodoReadItems,
  id,
  pythonJson,
  readCapabilities,
  readExcludedAgents,
  readNoFollowup,
  readResume,
  readScopes,
  structureCanonicalTodo,
  withoutNull,
  writeScopes,
} from "../../loopx/control_plane/todos/read_codec.ts";

test("read_codec null and empty fast paths preserve exact normalization semantics", () => {
  assert.equal(id(null), null);
  assert.equal(id("todo_ab"), null);
  assert.equal(id("  TODO_abc123  "), "todo_abc123");

  assert.deepEqual(withoutNull({a: 1, b: null, c: undefined, d: "", e: false}), {a: 1, d: "", e: false});
  assert.deepEqual(readExcludedAgents(null), []);
  assert.deepEqual(readExcludedAgents(""), []);
  assert.deepEqual(readExcludedAgents([]), []);
  assert.deepEqual(readExcludedAgents("agent-b, agent-a"), ["agent-a", "agent-b"]);

  assert.equal(readNoFollowup(null), null);
  assert.equal(readNoFollowup(""), null);
  assert.equal(readNoFollowup(true), true);

  assert.equal(readResume(null), null);
  assert.equal(readResume(""), null);
  assert.equal(readResume("   "), null);
  assert.equal(readResume("todo_done:todo_abc123"), "todo_done:todo_abc123");

  assert.deepEqual(readCapabilities(null), []);
  assert.deepEqual(readCapabilities([]), []);
  assert.deepEqual(writeScopes(null), []);
  assert.deepEqual(writeScopes([]), []);
  assert.deepEqual(readScopes(null), []);
  assert.deepEqual(readScopes([]), []);

  assert.equal(pythonJson({b: "é", a: 1}), '{"a":1,"b":"\\u00e9"}');
  assert.equal(pythonJson({b: "plain", a: 1}), '{"a":1,"b":"plain"}');
});

test("canonicalTodoReadItems and structureCanonicalTodo preserve metadata and avoid mutating input", () => {
  const source = {
    schema_version: "todo_domain_record_v0",
    todo_id: "todo_codec_fast_1",
    role: "agent",
    status: "open",
    done: false,
    text: "[P1] Validate codec fast path",
    archive_state: "active",
    action_kind: "  CODE_CHANGE ",
    task_domain: " control.plane ",
    capability_binding_ref: "cap:binding-1",
    created_at: "2026-01-01T00:00:00Z",
  };
  const snapshot = structuredClone(source);
  const readItems = canonicalTodoReadItems([source]);
  assert.equal(readItems.length, 1);
  assert.equal(readItems[0]!.schema_version, "todo_item_v0");
  assert.equal(readItems[0]!.source_section, "Agent Todo");
  assert.equal(readItems[0]!.index, 1);

  const structured = structureCanonicalTodo(readItems[0]!, "agent", "Agent Todo");
  assert.equal(structured.action_kind, "code_change");
  assert.equal(structured.task_domain, "control.plane");
  assert.equal(structured.capability_binding_ref, "cap:binding-1");
  assert.equal(structured.priority, "P1");
  assert.deepEqual(source, snapshot);
});

test("read_codec preserves falsy-value parity for false and 0 in listValues and readNoFollowup", () => {
  assert.deepEqual(readCapabilities(false), []);
  assert.deepEqual(readCapabilities(0), []);
  assert.deepEqual(writeScopes(false), []);
  assert.deepEqual(writeScopes(0), []);
  assert.equal(readNoFollowup(0), null);
  assert.equal(readNoFollowup(false), false);
  assert.equal(readNoFollowup(true), true);
  assert.equal(readNoFollowup("0"), false);
  assert.equal(readNoFollowup("1"), true);
});
