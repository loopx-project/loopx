import assert from "node:assert/strict";
import test from "node:test";

import {
  createEffectRuntimeHandlers,
  dispatchEffectRuntimeMethod,
} from "../../loopx/control_plane/effect_runtime_handlers.ts";

const handlers = createEffectRuntimeHandlers({
  fingerprint: "test-fingerprint",
  requestShutdown: () => undefined,
});

const baseFacts = {
  goal_id: "goal-alpha",
  explicit_registry: false,
  has_runtime_root: false,
  invoked_registry_path: "/runtime/registry.global.json",
  global_registry_path: "/runtime/registry.global.json",
  invoked_registry_exists: false,
  invoked_has_goal: false,
  invoked_has_common_runtime_root: false,
  global_registry_exists: true,
  global_has_goal: true,
  global_goal_matches_invoked_registry: false,
  source_registry_path: null,
  goal_repo_path: "/repo",
  source_registry_exists: false,
  source_has_goal: false,
};

test("global-authoritative Goal without source_registry routes directly to global registry without sync", async () => {
  const result = await dispatchEffectRuntimeMethod(
    handlers,
    "goal.thread_binding.route.decide",
    baseFacts,
  ) as Record<string, unknown>;
  assert.deepEqual(result, {
    kind: "route",
    target_registry: "/runtime/registry.global.json",
    global_registry: "/runtime/registry.global.json",
    sync_to_global: false,
  });
});

test("explicit --registry project file routes to that file and syncs when runtime root or global registry owns the Goal", async () => {
  const withoutSync = await dispatchEffectRuntimeMethod(
    handlers,
    "goal.thread_binding.route.decide",
    {
      ...baseFacts,
      explicit_registry: true,
      invoked_registry_path: "/repo/.loopx/registry.json",
      invoked_registry_exists: true,
      invoked_has_goal: true,
      global_has_goal: false,
    },
  ) as Record<string, unknown>;
  assert.equal(withoutSync.kind, "route");
  assert.equal(withoutSync.target_registry, "/repo/.loopx/registry.json");
  assert.equal(withoutSync.sync_to_global, false);

  const withSync = await dispatchEffectRuntimeMethod(
    handlers,
    "goal.thread_binding.route.decide",
    {
      ...baseFacts,
      explicit_registry: true,
      has_runtime_root: true,
      invoked_registry_path: "/repo/.loopx/registry.json",
      invoked_registry_exists: true,
      invoked_has_goal: true,
      global_has_goal: false,
    },
  ) as Record<string, unknown>;
  assert.equal(withSync.kind, "route");
  assert.equal(withSync.sync_to_global, true);

  const withCollidingGlobalGoal = await dispatchEffectRuntimeMethod(
    handlers,
    "goal.thread_binding.route.decide",
    {
      ...baseFacts,
      explicit_registry: true,
      has_runtime_root: false,
      invoked_has_common_runtime_root: false,
      invoked_registry_path: "/repo/.loopx/registry.json",
      invoked_registry_exists: true,
      invoked_has_goal: true,
      global_has_goal: true,
      global_goal_matches_invoked_registry: false,
    },
  ) as Record<string, unknown>;
  assert.deepEqual(withCollidingGlobalGoal, {
    kind: "route",
    target_registry: "/repo/.loopx/registry.json",
    global_registry: "/runtime/registry.global.json",
    sync_to_global: false,
  });

  const withGlobalGoal = await dispatchEffectRuntimeMethod(
    handlers,
    "goal.thread_binding.route.decide",
    {
      ...baseFacts,
      explicit_registry: true,
      has_runtime_root: false,
      invoked_has_common_runtime_root: false,
      invoked_registry_path: "/repo/.loopx/registry.json",
      invoked_registry_exists: true,
      invoked_has_goal: true,
      global_has_goal: true,
      global_goal_matches_invoked_registry: true,
    },
  ) as Record<string, unknown>;
  assert.deepEqual(withGlobalGoal, {
    kind: "route",
    target_registry: "/repo/.loopx/registry.json",
    global_registry: "/runtime/registry.global.json",
    sync_to_global: true,
  });
});

test("project source_registry inside repo routes with sync_to_global=true and rejects invalid/missing/stale targets", async () => {
  const ok = await dispatchEffectRuntimeMethod(
    handlers,
    "goal.thread_binding.route.decide",
    {
      ...baseFacts,
      source_registry_path: "/repo/.loopx/registry.json",
      source_registry_exists: true,
      source_has_goal: true,
    },
  ) as Record<string, unknown>;
  assert.deepEqual(ok, {
    kind: "route",
    target_registry: "/repo/.loopx/registry.json",
    global_registry: "/runtime/registry.global.json",
    sync_to_global: true,
  });

  const outside = await dispatchEffectRuntimeMethod(
    handlers,
    "goal.thread_binding.route.decide",
    {
      ...baseFacts,
      source_registry_path: "/other/.loopx/registry.json",
      source_registry_exists: true,
      source_has_goal: true,
    },
  ) as Record<string, unknown>;
  assert.equal(outside.kind, "reject");
  assert.equal(outside.error_kind, "source_registry_invalid");

  const missingFile = await dispatchEffectRuntimeMethod(
    handlers,
    "goal.thread_binding.route.decide",
    {
      ...baseFacts,
      source_registry_path: "/repo/.loopx/registry.json",
      source_registry_exists: false,
      source_has_goal: false,
    },
  ) as Record<string, unknown>;
  assert.equal(missingFile.kind, "reject");
  assert.equal(missingFile.error_kind, "source_registry_missing");

  const missingGoal = await dispatchEffectRuntimeMethod(
    handlers,
    "goal.thread_binding.route.decide",
    {
      ...baseFacts,
      source_registry_path: "/repo/.loopx/registry.json",
      source_registry_exists: true,
      source_has_goal: false,
    },
  ) as Record<string, unknown>;
  assert.equal(missingGoal.kind, "reject");
  assert.equal(missingGoal.error_kind, "source_registry_goal_missing");
});
