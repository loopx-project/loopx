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

const baseRegistrationFacts = {
  goal_id: "goal-alpha",
  route_status: "global_runtime",
  invoked_registry_path: "/runtime/registry.global.json",
  source_registry_path: "/runtime/registry.global.json",
  global_registry_path: "/chat/registry.global.json",
  canonical_invoked_global_registry_path: "/runtime/registry.global.json",
  canonical_global_registry_path: "/chat/registry.global.json",
  invoked_registry_exists: true,
  global_registry_exists: false,
  global_goal_is_projection: false,
  repo_project_registry_has_goal: false,
};

test("agent registration routes global-owned Chat Goal directly to canonical shared registry without sync", async () => {
  const result = await dispatchEffectRuntimeMethod(
    handlers,
    "goal.agent_registration.route.decide",
    baseRegistrationFacts,
  ) as Record<string, unknown>;
  assert.deepEqual(result, {
    kind: "route",
    target_registry: "/runtime/registry.global.json",
    global_registry: "/runtime/registry.global.json",
    sync_to_global: false,
  });
});

test("agent registration rejects damaged global projections, split-brain repo copies, and non-canonical shared files", async () => {
  const damagedProjection = await dispatchEffectRuntimeMethod(
    handlers,
    "goal.agent_registration.route.decide",
    {
      ...baseRegistrationFacts,
      global_goal_is_projection: true,
    },
  ) as Record<string, unknown>;
  assert.equal(damagedProjection.kind, "reject");
  assert.equal(damagedProjection.error_kind, "source_registry_missing");

  const splitBrainRepo = await dispatchEffectRuntimeMethod(
    handlers,
    "goal.agent_registration.route.decide",
    {
      ...baseRegistrationFacts,
      repo_project_registry_has_goal: true,
    },
  ) as Record<string, unknown>;
  assert.equal(splitBrainRepo.kind, "reject");
  assert.equal(splitBrainRepo.error_kind, "source_registry_missing");

  const nonCanonical = await dispatchEffectRuntimeMethod(
    handlers,
    "goal.agent_registration.route.decide",
    {
      ...baseRegistrationFacts,
      invoked_registry_path: "/runtime/alternate.json",
    },
  ) as Record<string, unknown>;
  assert.equal(nonCanonical.kind, "reject");
  assert.equal(nonCanonical.error_kind, "non_canonical_global_registry");
});

test("agent registration routes source_registry and project_registry modes with exact sync targets", async () => {
  const viaGlobalProjection = await dispatchEffectRuntimeMethod(
    handlers,
    "goal.agent_registration.route.decide",
    {
      ...baseRegistrationFacts,
      route_status: "source_registry",
      source_registry_path: "/repo/.loopx/registry.json",
      invoked_registry_exists: true,
    },
  ) as Record<string, unknown>;
  assert.deepEqual(viaGlobalProjection, {
    kind: "route",
    target_registry: "/repo/.loopx/registry.json",
    global_registry: "/runtime/registry.global.json",
    sync_to_global: true,
  });

  const directProject = await dispatchEffectRuntimeMethod(
    handlers,
    "goal.agent_registration.route.decide",
    {
      ...baseRegistrationFacts,
      route_status: "project_registry",
      invoked_registry_path: "/repo/.loopx/registry.json",
      source_registry_path: "/repo/.loopx/registry.json",
      global_registry_path: "/runtime/registry.global.json",
      canonical_invoked_global_registry_path: "/repo/.loopx/registry.global.json",
      canonical_global_registry_path: "/runtime/registry.global.json",
      global_registry_exists: true,
    },
  ) as Record<string, unknown>;
  assert.deepEqual(directProject, {
    kind: "route",
    target_registry: "/repo/.loopx/registry.json",
    global_registry: "/runtime/registry.global.json",
    sync_to_global: true,
  });
});
