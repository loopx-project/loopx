import assert from "node:assert/strict";
import test from "node:test";

import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";
import {EffectRuntimeRequestError} from "../../loopx/control_plane/effect_runtime_errors.ts";
import {createEffectRuntimeHandlers} from "../../loopx/control_plane/effect_runtime_handlers.ts";
import {
  QUOTA_SELECTED_TODO_PROJECTION_REQUEST_SCHEMA,
  QUOTA_SELECTED_TODO_PROJECTION_RESULT_SCHEMA,
  QUOTA_SELECTED_TODO_SCHEMA_VERSION,
  evaluateSelectedTodoProjectionPolicy,
  lookupRawTodo,
  projectSelectedTodo,
  resolveSelectedTodoWriteContract,
} from "../../loopx/control_plane/quota/selected_todo_projection_policy.ts";

test("projectSelectedTodo prioritizes deferred resume candidates, computes content_revision, and attaches continuation_hint", () => {
  const projected = projectSelectedTodo({
    agentLaneNextAction: {todo_id: "todo_fallback", text: "Fallback task"},
    workLaneContract: null,
    agentScopeFrontier: {
      action: "successor_replan_required",
      deferred_resume_candidates: [
        {
          todo_id: "todo_resume_1",
          text: "  Resume   migrated   pipeline  ",
          task_class: "advancement_task",
          status: "open",
          note: "Check verification receipt first",
          agent_id: "agent_a",
        },
      ],
    },
  });
  assert.ok(projected !== null);
  assert.equal(projected.schema_version, QUOTA_SELECTED_TODO_SCHEMA_VERSION);
  assert.equal(projected.source, "agent_scope_frontier.deferred_resume_candidates");
  assert.equal(projected.todo_id, "todo_resume_1");
  assert.equal(projected.text, "Resume migrated pipeline");
  assert.equal(projected._context_text_display_only, true);
  assert.match(String(projected.content_revision), /^sha256:[a-f0-9]{64}$/u);
  assert.equal(projected.continuation_hint, "Check verification receipt first");
});

test("projectSelectedTodo falls back to work_lane_contract items and selected_todo_id stub", () => {
  const fromItem = projectSelectedTodo({
    agentLaneNextAction: null,
    workLaneContract: {
      selected_todo_id: "todo_mon_1",
      monitor_due_items: [
        {id: "todo_mon_1", text: "Watch PR status", task_class: "continuous_monitor", status: "open"},
      ],
    },
  });
  assert.ok(fromItem !== null);
  assert.equal(fromItem.source, "work_lane_contract.monitor_due_items");
  assert.equal(fromItem.todo_id, "todo_mon_1");
  assert.equal(fromItem.continuation_hint, undefined);

  const stub = projectSelectedTodo({
    agentLaneNextAction: null,
    workLaneContract: {selected_todo_id: "todo_stub_9"},
  });
  assert.deepEqual(stub, {
    schema_version: QUOTA_SELECTED_TODO_SCHEMA_VERSION,
    source: "work_lane_contract.selected_todo_id",
    todo_id: "todo_stub_9",
  });
});

test("lookupRawTodo and resolveSelectedTodoWriteContract enrich missing write-contract fields", () => {
  const rawSummary = {
    first_open_items: [],
    task_orchestration_authority: {
      candidate_items: [
        {
          todo_id: "todo_write_1",
          required_write_scopes: ["loopx/control_plane/quota/"],
          task_repository: "loopx-project/loopx",
          required_capabilities: ["repo_write"],
        },
      ],
    },
  };
  assert.equal(lookupRawTodo(rawSummary, "TODO_WRITE_1")?.task_repository, "loopx-project/loopx");

  const enriched = resolveSelectedTodoWriteContract(
    {todo_id: "todo_write_1", task_repository: "existing-repo"},
    [rawSummary],
  );
  assert.deepEqual(enriched, {
    todo_id: "todo_write_1",
    task_repository: "existing-repo",
    required_write_scopes: ["loopx/control_plane/quota/"],
    required_capabilities: ["repo_write"],
  });
});

test("quota.selected_todo.project handler dispatches cleanly and fails closed on invalid requests", async () => {
  const handlers = createEffectRuntimeHandlers({
    fingerprint: "synthetic",
    requestShutdown() {},
  });
  const handler = handlers.get("quota.selected_todo.project");
  assert.ok(handler, "quota.selected_todo.project handler must be registered");

  const result = (await handler({
    schema_version: QUOTA_SELECTED_TODO_PROJECTION_REQUEST_SCHEMA,
    operation: "project",
    agent_lane_next_action: {todo_id: "todo_001", text: "Ship TS owner"},
    work_lane_contract: null,
  })) as JsonObject;
  assert.equal(result.schema_version, QUOTA_SELECTED_TODO_PROJECTION_RESULT_SCHEMA);
  assert.equal((result.result as JsonObject).todo_id, "todo_001");

  assert.throws(
    () =>
      evaluateSelectedTodoProjectionPolicy({
        schema_version: "wrong_schema",
        operation: "project",
      }),
    EffectRuntimeRequestError,
  );
  assert.throws(
    () =>
      evaluateSelectedTodoProjectionPolicy({
        schema_version: QUOTA_SELECTED_TODO_PROJECTION_REQUEST_SCHEMA,
        operation: "unknown_op",
      }),
    EffectRuntimeRequestError,
  );
});
