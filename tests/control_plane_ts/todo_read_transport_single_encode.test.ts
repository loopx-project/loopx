import assert from "node:assert/strict";
import test from "node:test";

import type { JsonObject } from "../../loopx/control_plane/effect_program.ts";
import {
  exchangeEffectRuntimeFrame,
  PRE_ENCODED_RESULT_JSON,
} from "../../loopx/control_plane/effect_runtime_exchange.ts";
import { TODO_READ_REQUEST } from "../../loopx/control_plane/todos/read_projection.ts";
import { readTodoRuntime } from "../../loopx/control_plane/todos/read_transport.ts";

test("exchangeEffectRuntimeFrame emits byte-identical frames for pre-encoded todo.read results", async () => {
  const token = "test-token-123";
  const item: JsonObject = {
    schema_version: "todo_item_v0",
    todo_id: "todo_000000000000000000000001",
    role: "agent",
    status: "open",
    done: false,
    archive_state: "active",
    source_section: "Agent Todo",
    index: 0,
    task_class: "advancement_task",
    text: "[P1] Single-encode transport verification 🚀",
    created_at: "2026-12-20T01:00:00Z",
    updated_at: "2026-12-20T01:05:00Z",
  };
  const requestPayload: JsonObject = {
    schema_version: TODO_READ_REQUEST,
    kind: "group",
    role: "agent",
    source_section: "Agent Todo",
    items: [item],
    lineage: [item],
    evaluated: false,
    rollout_events: [],
    observed_at: 1797738000,
    evaluated_at: "2026-12-20T06:00:00Z",
  };

  const directResult = await readTodoRuntime(requestPayload);
  const preEncoded = (directResult as Record<symbol, unknown>)[PRE_ENCODED_RESULT_JSON];
  assert.equal(typeof preEncoded, "string");
  assert.equal(preEncoded, JSON.stringify(directResult));
  // Non-enumerable symbol must not appear in Object.keys or JSON.stringify.
  assert.equal(Object.keys(directResult).includes(String(PRE_ENCODED_RESULT_JSON)), false);

  const handlers = new Map([
    ["todo.read", async () => directResult],
    ["todo.read.plain", async () => ({ ...directResult })],
  ]);

  const wireReq1 = JSON.stringify({
    schema_version: "loopx_effect_runtime_request_v0",
    request_id: "req-single-encode",
    token,
    method: "todo.read",
    params: {},
  });
  const wireReq2 = JSON.stringify({
    schema_version: "loopx_effect_runtime_request_v0",
    request_id: "req-single-encode",
    token,
    method: "todo.read.plain",
    params: {},
  });

  const out1 = await exchangeEffectRuntimeFrame(wireReq1, token, handlers);
  const out2 = await exchangeEffectRuntimeFrame(wireReq2, token, handlers);
  assert.ok(out1.frame && out2.frame);
  assert.equal(out1.frame.equals(out2.frame), true);
});

test("exchangeEffectRuntimeFrame handles null and primitive handler results safely", async () => {
  const token = "test-token-null";
  const handlers = new Map<string, () => Promise<unknown>>([
    ["returns.null", async () => null],
    ["returns.bool", async () => true],
    ["returns.string", async () => "ok"],
  ]);
  for (const [method, expected] of [
    ["returns.null", null],
    ["returns.bool", true],
    ["returns.string", "ok"],
  ] as const) {
    const wire = JSON.stringify({
      schema_version: "loopx_effect_runtime_request_v0",
      request_id: `req-${method}`,
      token,
      method,
      params: {},
    });
    const out = await exchangeEffectRuntimeFrame(wire, token, handlers as never);
    assert.ok(out.frame);
    const parsed = JSON.parse(out.frame.toString("utf8"));
    assert.equal(parsed.ok, true);
    assert.deepEqual(parsed.result, expected);
  }
});
