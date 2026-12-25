import assert from "node:assert/strict";
import test from "node:test";
import {
  ASYNC_SUBAGENT_LIST_SCHEMA_VERSION,
  ASYNC_SUBAGENT_MAX_ACTIVE_CHILDREN,
  ASYNC_SUBAGENT_MAX_DEPTH,
  ASYNC_SUBAGENT_MAX_GLOBAL_ACTIVE_CHILDREN,
  ASYNC_SUBAGENT_MAX_LIST_ITEMS,
  ASYNC_SUBAGENT_MAX_MESSAGE_CHARS,
  ASYNC_SUBAGENT_SPAWN_PLAN_SCHEMA_VERSION,
  evaluateAsyncSubagentCallbackPlan,
  evaluateAsyncSubagentSpawnPlan,
  projectAsyncSubagentList,
} from "../../loopx/control_plane/collaboration/async_subagent.ts";
import { EffectRuntimeRequestError } from "../../loopx/control_plane/effect_runtime_errors.ts";

test("spawn plan creates cross-model child metadata and inherits defaults", () => {
  const plan = evaluateAsyncSubagentSpawnPlan({
    parent_session_id: "parent-123",
    parent_turn_id: "turn-1",
    goal_id: "goal-alpha",
    parent_agent_id: "agy-cli",
    parent_depth: 0,
    active_child_count: 1,
    role: "Security Reviewer",
    prompt: "Audit the auth boundary",
    agent_id: "codex",
    model: "o3",
    reasoning_effort: "high",
    workspace_path: "/tmp/repo",
  });

  assert.equal(plan.schema_version, ASYNC_SUBAGENT_SPAWN_PLAN_SCHEMA_VERSION);
  assert.equal(plan.depth, 1);
  assert.equal(plan.child_channel_id, `subagent.${plan.child_id}`);
  assert.equal(plan.agent_id, "codex");
  assert.equal(plan.model, "o3");
  assert.equal(plan.reasoning_effort, "high");
  assert.equal(plan.callback_mode, "auto_wake");
  assert.equal(plan.async_subagent_meta.parent_session_id, "parent-123");
  assert.equal(plan.async_subagent_meta.parent_turn_id, "turn-1");
  assert.equal(plan.async_subagent_meta.callback_state, "pending");

  const inherited = evaluateAsyncSubagentSpawnPlan({
    parent_session_id: "parent-123",
    parent_agent_id: "agy-cli",
    parent_depth: 1,
    active_child_count: 0,
    role: "Helper",
    prompt: "Summarize tests",
  });
  assert.equal(inherited.agent_id, "agy-cli");
  assert.equal(inherited.depth, 2);
});

test("spawn plan enforces max depth, max concurrency, and allowlisted agents", () => {
  assert.throws(
    () =>
      evaluateAsyncSubagentSpawnPlan({
        parent_session_id: "p1",
        parent_agent_id: "codex",
        parent_depth: ASYNC_SUBAGENT_MAX_DEPTH,
        active_child_count: 0,
        role: "Too Deep",
        prompt: "Recurse",
      }),
    (err: unknown) => err instanceof EffectRuntimeRequestError && err.code === "max_depth_exceeded",
  );

  assert.throws(
    () =>
      evaluateAsyncSubagentSpawnPlan({
        parent_session_id: "p1",
        parent_agent_id: "codex",
        parent_depth: 0,
        active_child_count: ASYNC_SUBAGENT_MAX_ACTIVE_CHILDREN,
        role: "Overflow",
        prompt: "Too many",
      }),
    (err: unknown) =>
      err instanceof EffectRuntimeRequestError && err.code === "max_active_children_exceeded",
  );

  assert.throws(
    () =>
      evaluateAsyncSubagentSpawnPlan({
        parent_session_id: "p1",
        parent_agent_id: "codex",
        parent_depth: 0,
        active_child_count: 0,
        global_active_child_count: ASYNC_SUBAGENT_MAX_GLOBAL_ACTIVE_CHILDREN,
        role: "Global Overflow",
        prompt: "Too many globally",
      }),
    (err: unknown) =>
      err instanceof EffectRuntimeRequestError && err.code === "max_global_active_children_exceeded",
  );

  // "scripted" is no longer allowed in production spawn plans.
  assert.throws(
    () =>
      evaluateAsyncSubagentSpawnPlan({
        parent_session_id: "p1",
        parent_agent_id: "scripted",
        parent_depth: 0,
        active_child_count: 0,
        role: "Scripted",
        prompt: "Run",
      }),
    (err: unknown) => err instanceof EffectRuntimeRequestError && err.code === "unsupported_agent",
  );

  const readOnlyPlan = evaluateAsyncSubagentSpawnPlan({
    parent_session_id: "p1",
    parent_agent_id: "codex",
    parent_permission_mode: "read_only",
    parent_depth: 0,
    active_child_count: 0,
    role: "RO Child",
    prompt: "Inspect",
  });
  assert.equal(readOnlyPlan.permission_mode, "read_only");
  assert.equal(readOnlyPlan.async_subagent_meta.permission_mode, "read_only");

  const unrestrictedPlan = evaluateAsyncSubagentSpawnPlan({
    parent_session_id: "p1",
    parent_agent_id: "codex",
    parent_permission_mode: "unrestricted_explicit",
    parent_depth: 0,
    active_child_count: 0,
    role: "RW Child",
    prompt: "Fix",
  });
  assert.equal(unrestrictedPlan.permission_mode, "unrestricted_explicit");

  assert.throws(
    () =>
      evaluateAsyncSubagentSpawnPlan({
        parent_session_id: "p1",
        parent_agent_id: "unknown-agent",
        parent_depth: 0,
        active_child_count: 0,
        role: "Bad Agent",
        prompt: "Run",
      }),
    (err: unknown) => err instanceof EffectRuntimeRequestError && err.code === "unsupported_agent",
  );

  assert.throws(
    () =>
      evaluateAsyncSubagentSpawnPlan({
        parent_session_id: "p1",
        parent_agent_id: "codex",
        parent_depth: 0,
        active_child_count: 0,
        role: "   ",
        prompt: "Run",
      }),
    EffectRuntimeRequestError,
  );
});

test("callback plan is idempotent, respects passive/unavailable parent, and bounds message size", () => {
  const already = evaluateAsyncSubagentCallbackPlan({
    child_session_id: "child-1",
    child_turn_id: "turn-1",
    parent_session_id: "parent-1",
    role: "Reviewer",
    agent_id: "codex",
    child_status: "completed",
    child_summary: "All good",
    parent_status: "idle",
    existing_callback_state: "delivered",
  });
  assert.deepEqual(already, { action: "noop_already_settled", callback_state: "delivered" });

  const passive = evaluateAsyncSubagentCallbackPlan({
    child_session_id: "child-1",
    child_turn_id: "turn-1",
    parent_session_id: "parent-1",
    role: "Reviewer",
    agent_id: "codex",
    child_status: "completed",
    child_summary: "Done",
    parent_status: "idle",
    callback_mode: "passive",
    existing_callback_state: "pending",
  });
  assert.deepEqual(passive, { action: "skip", reason: "passive_mode" });

  const closedParent = evaluateAsyncSubagentCallbackPlan({
    child_session_id: "child-1",
    child_turn_id: "turn-1",
    parent_session_id: "parent-1",
    role: "Reviewer",
    agent_id: "codex",
    child_status: "completed",
    child_summary: "Done",
    parent_status: "closed",
    existing_callback_state: "pending",
  });
  assert.deepEqual(closedParent, { action: "skip", reason: "parent_unavailable" });

  const busy = evaluateAsyncSubagentCallbackPlan({
    child_session_id: "child-1",
    child_turn_id: "turn-9",
    parent_session_id: "parent-1",
    role: "Reviewer",
    agent_id: "codex",
    model: "o3",
    child_status: "failed",
    error_code: "timeout",
    child_summary: "X".repeat(10_000),
    parent_status: "busy",
    existing_callback_state: "pending",
  });
  assert.equal(busy.action, "deliver");
  if (busy.action === "deliver") {
    assert.equal(busy.delivery_mode, "enqueue");
    assert.equal(busy.callback_id, "subagent_cb_child-1_turn-9");
    assert.equal(busy.client_ingress_id, busy.callback_id);
    assert.ok(busy.message.startsWith("[LoopX Subagent Result]\n"));
    assert.ok(busy.message.includes("Error: timeout"));
    assert.ok(busy.message.length <= ASYNC_SUBAGENT_MAX_MESSAGE_CHARS);
  }

  const cancelled = evaluateAsyncSubagentCallbackPlan({
    child_session_id: "child-2",
    child_turn_id: "turn-2",
    parent_session_id: "parent-1",
    role: "Worker",
    agent_id: "agy-cli",
    child_status: "interrupted",
    child_summary: "",
    parent_status: "idle",
    existing_callback_state: "pending",
  });
  assert.equal(cancelled.action, "deliver");
  if (cancelled.action === "deliver") {
    assert.equal(cancelled.delivery_mode, "start_immediately");
    assert.ok(cancelled.message.includes("Status: cancelled"));
  }
});

test("list projection filters by parent, sorts active first, and caps at 32 items", () => {
  const items = Array.from({ length: 40 }, (_, index) => ({
    session_id: `child-${index}`,
    status: "ready",
    active_turn_id: index === 3 ? "t-3" : null,
    agent_id: "codex",
    requested_agent_model_id: "o3",
    created_at: `2026-01-01T00:${String(index).padStart(2, "0")}:00Z`,
    updated_at: `2026-01-01T00:${String(index).padStart(2, "0")}:00Z`,
    last_activity_at: `2026-01-01T00:${String(index).padStart(2, "0")}:00Z`,
    async_subagent: {
      parent_session_id: index === 0 ? "other-parent" : "parent-1",
      role: `Role ${index}`,
      depth: 1,
      callback_mode: "auto_wake",
      callback_state: index === 3 ? "pending" : "delivered",
    },
    latest_turn: {
      turn_id: `t-${index}`,
      status: index === 3 ? "running" : "completed",
      error_code: null,
    },
  }));

  const result = projectAsyncSubagentList({ parent_session_id: "parent-1", items });
  assert.equal(result.schema_version, ASYNC_SUBAGENT_LIST_SCHEMA_VERSION);
  assert.equal(result.total_count, 39);
  assert.equal(result.active_count, 1);
  assert.equal(result.truncated, true);
  assert.equal(result.subagents.length, ASYNC_SUBAGENT_MAX_LIST_ITEMS);
  assert.equal(result.subagents[0]?.child_session_id, "child-3");
  assert.equal(result.subagents[0]?.status, "running");
  assert.equal(result.subagents[1]?.child_session_id, "child-39");
});
