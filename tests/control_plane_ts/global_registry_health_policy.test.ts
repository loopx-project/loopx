import assert from "node:assert/strict";
import test from "node:test";

import {EffectRuntimeRequestError} from "../../loopx/control_plane/effect_runtime_errors.ts";
import {evaluateGlobalRegistryHealthPolicy} from "../../loopx/control_plane/goals/global_registry_health_policy.ts";

test("route_collision and collision_message detect changed route fields with resolved source paths", () => {
  const existing = {
    id: "goal-alpha",
    source_registry: "/tmp/a/../project-a/registry.json",
    repo: "/tmp/project-a",
    state_file: "/tmp/project-a/state.json",
  };
  const sameResolved = {
    id: "goal-alpha",
    source_registry: "/tmp/project-a/registry.json",
    repo: "/tmp/project-a",
    state_file: "/tmp/project-a/state.json",
  };
  const resolvedSources = {
    "/tmp/a/../project-a/registry.json": "/tmp/project-a/registry.json",
    "/tmp/project-a/registry.json": "/tmp/project-a/registry.json",
    "/tmp/project-b/registry.json": "/tmp/project-b/registry.json",
  };

  assert.equal(
    evaluateGlobalRegistryHealthPolicy({
      action: "route_collision",
      existing,
      incoming: sameResolved,
      resolved_sources: resolvedSources,
    }).collision,
    null,
  );

  const collisionResult = evaluateGlobalRegistryHealthPolicy({
    action: "route_collision",
    existing,
    incoming: {
      id: "goal-alpha",
      source_registry: "/tmp/project-b/registry.json",
      repo: "/tmp/project-b",
      state_file: "/tmp/project-a/state.json",
    },
    resolved_sources: resolvedSources,
  });
  const collision = collisionResult.collision as Record<string, unknown>;
  assert.deepEqual(collision.changed_fields, ["source_registry", "repo"]);
  assert.equal(collision.goal_id, "goal-alpha");

  const msg = evaluateGlobalRegistryHealthPolicy({
    action: "collision_message",
    collision,
  }).message;
  assert.match(String(msg), /global route collision for goal_id goal-alpha: source_registry, repo would change/);
});

test("preserve_attention_override respects cross-source, same-source, and clear_attention_override", () => {
  const existing = {
    id: "goal-alpha",
    source_registry: "/tmp/project-a/registry.json",
    waiting_on: "user",
    attention_status: "needs_input",
    operator_question: "Approve?",
    attention_override_synced_from: "/tmp/other/registry.json",
  };
  const resolvedSources = {
    "/tmp/project-a/registry.json": "/tmp/project-a/registry.json",
    "/tmp/project-b/registry.json": "/tmp/project-b/registry.json",
  };

  const crossSource = evaluateGlobalRegistryHealthPolicy({
    action: "preserve_attention_override",
    existing,
    incoming: {
      id: "goal-alpha",
      source_registry: "/tmp/project-b/registry.json",
      waiting_on: "",
    },
    resolved_sources: resolvedSources,
  }).merged as Record<string, unknown>;
  assert.equal(crossSource.waiting_on, "user");
  assert.equal(crossSource.attention_status, "needs_input");
  assert.equal(crossSource.operator_question, "Approve?");
  assert.equal(crossSource.attention_override_synced_from, "/tmp/other/registry.json");

  const sameSource = evaluateGlobalRegistryHealthPolicy({
    action: "preserve_attention_override",
    existing,
    incoming: {
      id: "goal-alpha",
      source_registry: "/tmp/project-a/registry.json",
    },
    resolved_sources: resolvedSources,
  }).merged as Record<string, unknown>;
  assert.equal(sameSource.waiting_on, undefined);

  const cleared = evaluateGlobalRegistryHealthPolicy({
    action: "preserve_attention_override",
    existing,
    incoming: {
      id: "goal-alpha",
      source_registry: "/tmp/project-b/registry.json",
      clear_attention_override: true,
    },
    resolved_sources: resolvedSources,
  }).merged as Record<string, unknown>;
  assert.equal(cleared.waiting_on, undefined);
  assert.equal("clear_attention_override" in cleared, false);
});

test("merge_goal_entries enforces collisions, keeps stable synced_at, and refreshes unchanged siblings", () => {
  const resolvedSources = {
    "/tmp/project-a/registry.json": "/tmp/project-a/registry.json",
    "/tmp/project-b/registry.json": "/tmp/project-b/registry.json",
  };
  const existing = [
    {
      id: "g1",
      source_registry: "/tmp/project-a/registry.json",
      repo: "/tmp/project-a",
      state_file: "/tmp/project-a/g1.json",
      synced_at: "2026-12-10T00:00:00Z",
    },
    {
      id: "g2",
      source_registry: "/tmp/project-a/registry.json",
      repo: "/tmp/project-a",
      state_file: "/tmp/project-a/g2.json",
      synced_at: "2026-12-10T00:00:00Z",
    },
  ];

  // Unchanged incoming preserves synced_at and does not bump unchanged sibling.
  const stable = evaluateGlobalRegistryHealthPolicy({
    action: "merge_goal_entries",
    existing,
    incoming: [{...existing[0], synced_at: "2026-12-11T00:00:00Z"}],
    unchanged_siblings: [{...existing[1], synced_at: "2026-12-11T00:00:00Z"}],
    allow_route_replacement: false,
    resolved_sources: resolvedSources,
  });
  const stableMerged = stable.merged as Array<Record<string, unknown>>;
  assert.equal(stableMerged[0]!.synced_at, "2026-12-10T00:00:00Z");
  assert.equal(stableMerged[1]!.synced_at, "2026-12-10T00:00:00Z");

  // Changed incoming refreshes matching unchanged sibling synced_at.
  const changed = evaluateGlobalRegistryHealthPolicy({
    action: "merge_goal_entries",
    existing,
    incoming: [{...existing[0], status: "active", synced_at: "2026-12-11T00:00:00Z"}],
    unchanged_siblings: [{...existing[1], synced_at: "2026-12-11T00:00:00Z"}],
    allow_route_replacement: false,
    resolved_sources: resolvedSources,
  });
  const changedMerged = changed.merged as Array<Record<string, unknown>>;
  assert.equal(changedMerged[0]!.synced_at, "2026-12-11T00:00:00Z");
  assert.equal(changedMerged[1]!.synced_at, "2026-12-11T00:00:00Z");

  // Route collision throws unless allow_route_replacement=true.
  const collidingIncoming = [
    {
      id: "g1",
      source_registry: "/tmp/project-b/registry.json",
      repo: "/tmp/project-b",
      state_file: "/tmp/project-b/g1.json",
      synced_at: "2026-12-11T00:00:00Z",
    },
  ];
  assert.throws(
    () =>
      evaluateGlobalRegistryHealthPolicy({
        action: "merge_goal_entries",
        existing,
        incoming: collidingIncoming,
        allow_route_replacement: false,
        resolved_sources: resolvedSources,
      }),
    EffectRuntimeRequestError,
  );

  const replaced = evaluateGlobalRegistryHealthPolicy({
    action: "merge_goal_entries",
    existing,
    incoming: collidingIncoming,
    allow_route_replacement: true,
    resolved_sources: resolvedSources,
  });
  assert.deepEqual(replaced.actions, ["g1:replaced-route"]);
  assert.equal((replaced.collisions as unknown[]).length, 1);
});

test("merge_project_entries merges identical/new projects and rejects conflicts", () => {
  const existing = [{project_id: "proj-a", root: "/tmp/a"}];
  const merged = evaluateGlobalRegistryHealthPolicy({
    action: "merge_project_entries",
    existing,
    incoming: [
      {project_id: "proj-a", root: "/tmp/a"},
      {project_id: "proj-b", root: "/tmp/b"},
    ],
  }).merged as Array<Record<string, unknown>>;
  assert.deepEqual(
    merged.map((p) => p.project_id),
    ["proj-a", "proj-b"],
  );

  assert.throws(
    () =>
      evaluateGlobalRegistryHealthPolicy({
        action: "merge_project_entries",
        existing,
        incoming: [{project_id: "proj-a", root: "/tmp/other"}],
      }),
    /global ProjectRecord conflicts with source registry: proj-a/,
  );
});

test("markdown renderers preserve Python scalar formatting and optional sections", () => {
  const retirement = String(
    evaluateGlobalRegistryHealthPolicy({
      action: "render_retirement_markdown",
      payload: {
        ok: true,
        dry_run: true,
        global_registry: "/tmp/global.json",
        wrote: false,
        backup_path: null,
        planned_retired_goal_ids: ["g-old"],
      },
    }).markdown,
  );
  assert.match(retirement, /- ok: `True`/);
  assert.match(retirement, /- wrote: `False`/);
  assert.match(retirement, /- backup_path: `None`/);
  assert.match(retirement, /## Explicit Goals\n- `g-old`/);

  const syncDenied = String(
    evaluateGlobalRegistryHealthPolicy({
      action: "render_sync_markdown",
      payload: {
        ok: false,
        dry_run: false,
        skipped: false,
        registry: "/tmp/src.json",
        global_registry: "/tmp/global.json",
        runtime_root: "/tmp/rt",
        source_goal_count: 1,
        global_goal_count: 2,
        error: "permission denied",
        write_denied: true,
        error_kind: "eacces",
        fallback_registry: "/tmp/src.json",
        project_registry_usable: true,
        recommended_action: "use project registry",
      },
    }).markdown,
  );
  assert.match(syncDenied, /- project_registry_usable: `True`/);
  assert.match(syncDenied, /- recommended_action: use project registry/);
});

test("evaluate_health_report projects missing, unreadable, and ok global registry diagnostics", () => {
  const missing = evaluateGlobalRegistryHealthPolicy({
    action: "evaluate_health_report",
    read_status: "missing",
    global_path: "/tmp/global.json",
    registry_path: "/tmp/local.json",
    current_is_global: false,
    include_member_ids: false,
    current_goal_count: 1,
    current_ids: ["g-local"],
    current_state_probes: [
      {
        goal_id: "g-local",
        state_path: "/tmp/local-state.json",
        state_exists: false,
        covered_by_global_missing: false,
      },
    ],
    global_goal_probes: [],
  });
  assert.equal(missing.available, false);
  assert.equal(missing.ok, true);
  assert.equal((missing.summary as Record<string, number>).action, 1);

  const unreadable = evaluateGlobalRegistryHealthPolicy({
    action: "evaluate_health_report",
    read_status: "unreadable",
    global_path: "/tmp/global.json",
    registry_path: "/tmp/local.json",
    current_is_global: false,
    include_member_ids: false,
    current_goal_count: 0,
    current_ids: [],
    current_state_probes: [],
    global_goal_probes: [],
  });
  assert.equal(unreadable.ok, false);
  assert.equal((unreadable.summary as Record<string, number>).high, 1);

  const okReport = evaluateGlobalRegistryHealthPolicy({
    action: "evaluate_health_report",
    read_status: "ok",
    global_path: "/tmp/global.json",
    registry_path: "/tmp/local.json",
    current_is_global: false,
    include_member_ids: true,
    current_goal_count: 1,
    current_ids: ["g-dup"],
    current_state_probes: [
      {
        goal_id: "g-dup",
        state_path: "/tmp/g-dup-state.json",
        state_exists: false,
        covered_by_global_missing: true,
      },
      {
        goal_id: "g-local-only",
        state_path: "/tmp/g-local-only.json",
        state_exists: false,
        covered_by_global_missing: false,
      },
    ],
    global_goal_probes: [
      {
        raw_id: "g-dup",
        goal_id: "g-dup",
        source_path: "/tmp/src-a.json",
        source_exists: false,
        state_path: "/tmp/g-dup-state.json",
        state_exists: false,
        stale_source: false,
      },
      {
        raw_id: "g-dup",
        goal_id: "g-dup",
        source_path: "/tmp/src-b.json",
        source_exists: true,
        state_path: null,
        state_exists: false,
        stale_source: true,
      },
      {
        raw_id: "g-extra",
        goal_id: "g-extra",
        source_path: "/tmp/src-c.json",
        source_exists: true,
        state_path: "/tmp/g-extra-state.json",
        state_exists: true,
        stale_source: false,
      },
    ],
  });
  assert.equal(okReport.available, true);
  assert.equal(okReport.ok, false);
  assert.deepEqual(okReport.global_goal_ids, ["g-dup", "g-extra"]);
  assert.deepEqual(okReport.current_registry_excluded_goal_ids, ["g-extra"]);
  const kinds = (okReport.findings as Array<Record<string, unknown>>).map((f) => f.kind);
  assert.deepEqual(kinds, [
    "duplicate_goal_id",
    "source_registry_missing",
    "state_file_missing",
    "stale_source_registry",
    "state_file_not_declared",
    "state_file_missing",
    "current_registry_scope_excludes_global_goals",
  ]);
  // Orphan guidance applies when both source and state are missing on g-dup.
  const findings = okReport.findings as Array<Record<string, unknown>>;
  assert.match(String(findings[1]!.recommended_action), /retire-global-goal --goal-id g-dup/);
  assert.match(String(findings[2]!.recommended_action), /retire-global-goal --goal-id g-dup/);
  // Covered current_state_probe for g-dup was deduplicated; g-local-only kept.
  assert.equal(findings[5]!.goal_id, "g-local-only");
});

test("unsupported action fails closed with EffectRuntimeRequestError", () => {
  assert.throws(
    () => evaluateGlobalRegistryHealthPolicy({action: "unknown_action"}),
    EffectRuntimeRequestError,
  );
});
