import assert from "node:assert/strict";
import test from "node:test";

import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";
import {EffectRuntimeRequestError} from "../../loopx/control_plane/effect_runtime_errors.ts";
import {createEffectRuntimeHandlers} from "../../loopx/control_plane/effect_runtime_handlers.ts";
import {EffectiveAction} from "../../loopx/control_plane/quota/effective_action.generated.ts";
import {
  TODO_USER_GATE_POLICY_REQUEST_SCHEMA,
  TODO_USER_GATE_POLICY_RESULT_SCHEMA,
  applyScopedUserGateFallbackPatch,
  buildGatePrompt,
  buildUserTodoNotification,
  evaluateTodoUserGatePolicy,
  hasOnlyOpenUserActions,
  openUserGateTodoItems,
  shouldNotifyUserOnOpenTodo,
} from "../../loopx/control_plane/todos/user_gate_policy.ts";

test("openUserGateTodoItems, hasOnlyOpenUserActions, and notification rules respect user_gate vs user_action", () => {
  const gateSummary: JsonObject = {
    open_count: 1,
    items: [
      {todo_id: "todo_g1", done: false, action_kind: "public_claim", text: "Approve release"},
      {todo_id: "todo_g1", done: false, action_kind: "public_claim", text: "Approve release"},
      {todo_id: "todo_done", done: true, task_class: "user_gate", text: "Done gate"},
    ],
  };
  assert.equal(openUserGateTodoItems(gateSummary).length, 1);
  assert.equal(hasOnlyOpenUserActions(gateSummary), false);

  const notif = buildUserTodoNotification({
    summary: gateSummary,
    state: "waiting",
    waitingOn: "user_or_controller",
  });
  assert.deepEqual(notif, {
    notify_user_on_gate: true,
    open_todo_notify_reason: "open user_gate todo requires owner decision before public_claim",
    open_todo_notification_policy: "repeat_until_resolved",
  });

  const actionOnlySummary: JsonObject = {
    open_count: 1,
    user_action_open_count: 1,
    items: [{todo_id: "todo_a1", done: false, task_class: "user_action", text: "FYI note"}],
  };
  assert.equal(hasOnlyOpenUserActions(actionOnlySummary), true);
  assert.equal(
    shouldNotifyUserOnOpenTodo({
      state: "waiting",
      waitingOn: "user_or_controller",
      userTodoSummary: actionOnlySummary,
    }),
    false,
  );
  assert.deepEqual(
    buildUserTodoNotification({
      summary: actionOnlySummary,
      state: "waiting",
      waitingOn: "user_or_controller",
    }),
    {},
  );
});

test("applyScopedUserGateFallbackPatch preserves workspace repair and activates scoped fallback", () => {
  const fallback: JsonObject = {
    recommended_action: "Advance non-gated task",
    reason: "Gate only blocks release lane",
  };
  const workspacePatch = applyScopedUserGateFallbackPatch({
    effectiveAction: EffectiveAction.AGENT_WORKSPACE_REPAIR,
    decision: "skip",
    executionObligation: {},
    fallback,
    replanDecisionAllowed: false,
  });
  assert.deepEqual(workspacePatch, {scoped_user_gate_fallback: fallback});

  const bypassPatch = applyScopedUserGateFallbackPatch({
    effectiveAction: EffectiveAction.QUOTA_SKIP,
    decision: "skip",
    executionObligation: {prior: true},
    fallback,
    replanDecisionAllowed: false,
  });
  assert.ok(bypassPatch !== null);
  assert.equal(bypassPatch.should_run, true);
  assert.equal(bypassPatch.decision, "safe_bypass_user_gate_fallback");
  assert.equal(bypassPatch.effective_action, EffectiveAction.SCOPED_USER_GATE_FALLBACK);
  assert.equal(bypassPatch.safe_bypass_allowed, true);
  assert.equal(bypassPatch.actionable_by_codex, true);
  assert.equal((bypassPatch.execution_obligation as JsonObject).prior, true);
});

test("buildGatePrompt formats operator questions, open todos, other-agent todos, and handler fails closed", async () => {
  assert.equal(
    buildGatePrompt({
      operatorQuestion: "",
      recommendedAction: "",
      nextHandoffCondition: "",
      missingGates: [],
      userTodoSummary: null,
    }),
    null,
  );

  const prompt = buildGatePrompt({
    operatorQuestion: "Approve merge?",
    recommendedAction: "Merge after review",
    nextHandoffCondition: "Owner reply",
    missingGates: ["merge_auth"],
    userTodoSummary: {
      open_count: 1,
      first_open_items: [{index: 2, text: "Approve PR #1"}],
    },
  });
  assert.ok(prompt !== null);
  assert.match(prompt, /问题：Approve merge\?/);
  assert.match(prompt, /2\. Approve PR #1/);

  const handlers = createEffectRuntimeHandlers({
    fingerprint: "synthetic",
    requestShutdown() {},
  });
  const handler = handlers.get("todo.user_gate.evaluate");
  assert.ok(handler, "todo.user_gate.evaluate handler must be registered");

  const resp = (await handler({
    schema_version: TODO_USER_GATE_POLICY_REQUEST_SCHEMA,
    operation: "open_todo_notify_reason",
    state: "focus_wait",
    waiting_on: "codex",
  })) as JsonObject;
  assert.equal(resp.schema_version, TODO_USER_GATE_POLICY_RESULT_SCHEMA);
  assert.match(String(resp.result), /focus_wait/);

  assert.throws(
    () =>
      evaluateTodoUserGatePolicy({
        schema_version: "wrong_schema",
        operation: "open_todo_notify_reason",
      }),
    EffectRuntimeRequestError,
  );
  assert.throws(
    () =>
      evaluateTodoUserGatePolicy({
        schema_version: TODO_USER_GATE_POLICY_REQUEST_SCHEMA,
        operation: "unknown_op",
      }),
    EffectRuntimeRequestError,
  );
});
