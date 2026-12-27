import assert from "node:assert/strict";
import test from "node:test";
import {boundConversationExecutorMatches, resolveConversationScope, projectConversationIdentity, stewardConversationIdentity} from "../../loopx/control_plane/collaboration/conversation_scope.ts";

test("result review narrows runtime effects without rewriting the original grant or native store", () => {
  const context = {kind: "project_workspace", project_ref: "a".repeat(24), workspace_path: "/synthetic/project",
    audience: "bound_owner", grant: "workspace_write", binding_id: "b".repeat(24),
    source_ref: "c".repeat(24), provider_ref: "d".repeat(24), operator_ref: "e".repeat(24)};
  const before = structuredClone(context);
  const normal = projectConversationIdentity({context});
  const review = projectConversationIdentity({context, read_only_review: true});
  assert.deepEqual(review.context, normal.context);
  assert.deepEqual(context, before);
  assert.equal(review.channel_id, normal.channel_id);
  assert.equal(review.host_store_key, undefined);
  assert.equal(review.sandbox, "read-only");
  assert.equal(normal.sandbox, "workspace-write");
  const config = review.host_config as Record<string, any>;
  assert.equal(config.permissions.loopx_workspace_only_read.filesystem[":workspace_roots"]["."], "read");
  assert.equal(config.permissions.loopx_workspace_only_read.filesystem[":root"], "deny");
  assert.equal(config.permissions.loopx_workspace_only_read.network.enabled, false);
  assert.deepEqual(config.features, {apps: false, multi_agent: false, multi_agent_v2: false});
  assert.equal(projectConversationIdentity({context: {...context, filesystem_scope: "workspace_only"},
    read_only_review: true}).host_store_key,
    projectConversationIdentity({context: {...context, filesystem_scope: "workspace_only"}}).host_store_key);
  assert.throws(() => projectConversationIdentity({context: {...context, audience: "local_owner"}, read_only_review: true}));
});

test("owner steward is independent of the selected project; project scope is exact", () => {
  assert.deepEqual(resolveConversationScope({channel_id: "manager", goal_id: "alpha"}),
    {kind: "owner_portfolio", goal_ids: null, private_conversation: true});
  for (const goal of ["alpha", "_alpha", ".alpha", "-alpha"]) {
    assert.deepEqual(resolveConversationScope({channel_id: `goal.${goal}`, goal_id: goal}),
      {kind: "owner_goal", goal_ids: [goal], private_conversation: true});
  }
});

test("a project name, role label or external anchor cannot grant a wider scope", () => {
  for (const input of [
    {channel_id: "goal.beta", goal_id: "alpha"},
    {channel_id: "goal.alpha"},
    {channel_id: "goal.loopx-manager", goal_id: "loopx-manager"},
    {channel_id: "task.alpha", goal_id: "alpha", role: "manager"},
    {channel_id: "manager.external.", goal_id: "alpha"},
    {channel_id: "goal.a/../b", goal_id: "a/../b"},
    {channel_id: "goal..", goal_id: "."},
    {channel_id: "goal...", goal_id: ".."},
    {channel_id: "goal.alpha", goal_id: "alpha", origin: "lark"},
    {channel_id: "goal.alpha", goal_id: "alpha", origin: "unknown"},
  ]) {
    assert.deepEqual(resolveConversationScope(input),
      {kind: "unavailable", goal_ids: [], private_conversation: false});
  }
  assert.deepEqual(resolveConversationScope({channel_id: "manager.external.audience", goal_id: "alpha"}),
    {kind: "external_audience", goal_ids: [], private_conversation: false});
});

test("declared project identity cannot fall back to a legacy manager channel", () => {
  const project = {kind: "project_workspace", project_ref: "a".repeat(24),
    workspace_path: "/synthetic/project", audience: "local_owner", grant: "workspace_read"};
  const bound = {...project, audience: "bound_owner", binding_id: "b".repeat(24),
    source_ref: "c".repeat(24), provider_ref: "d".repeat(24), operator_ref: "e".repeat(24)};
  const group = {...bound, audience: "bound_group", filesystem_scope: "workspace_only",
    group_ref: "f".repeat(24), topic_ref: "0".repeat(24)};
  for (const context of [project, bound, group, {...project, grant: "invalid"}]) {
    for (const identity of [
      {channel_id: "manager", goal_id: null, origin: "web"},
      {channel_id: "manager", goal_id: "alpha", origin: "web"},
      {channel_id: "manager", goal_id: "loopx-manager", origin: "web"},
      {channel_id: "manager.external.audience", goal_id: null, origin: "lark"},
    ]) {
      assert.deepEqual(resolveConversationScope({...identity, project_context: context}),
        {kind: "unavailable", goal_ids: [], private_conversation: false});
    }
  }
  // A nullable transport projection alone does not change a legacy manager.
  for (const goal of [undefined, "alpha", "loopx-manager"]) {
    assert.deepEqual(resolveConversationScope({channel_id: "manager", goal_id: goal, project_context: null}),
      {kind: "owner_portfolio", goal_ids: null, private_conversation: true});
  }
  for (const channel of ["manager", "manager.external.audience"]) {
    assert.deepEqual(resolveConversationScope({channel_id: channel, goal_id: null}),
      {kind: "unavailable", goal_ids: [], private_conversation: false});
  }
});


test("steward metadata formatting keeps the original audience with no execution tools", () => {
  const context = {kind: "bound_steward", project_ref: "a".repeat(24), workspace_path: "/synthetic/project",
    audience: "bound_owner", grant: "portfolio_read", binding_id: "b".repeat(24), goal_ids: ["work"],
    source_ref: "c".repeat(24), provider_ref: "d".repeat(24), operator_ref: "e".repeat(24)};
  const review = stewardConversationIdentity({context, metadata_review: true}) as Record<string, any>;
  assert.deepEqual(review.context, context);
  assert.equal(review.channel_id, stewardConversationIdentity({context}).channel_id);
  assert.equal(review.host_store_key, undefined);
  assert.equal(review.host_config.features.shell_tool, false);
  assert.equal(review.host_config.features.apply_patch_freeform, false);
  assert.equal(review.host_config.permissions.loopx_workspace_only_read.network.enabled, false);
  assert.throws(() => stewardConversationIdentity({context: {...context, audience: "bound_group"}, metadata_review: true}));
});

test("boundConversationExecutorMatches validates bidirectional flexible fallback", () => {
  const row = {context_kind: "steward", audience: "owner", executor_endpoint_id: "codex"};
  const allocation = {
    schema_version: "manager_executor_allocation_v0",
    selection_policy: "flexible",
    configured_endpoint: "codex",
    executor_endpoint: "antigravity",
    allocation_reason: "flexible_availability_fallback",
    configuration_revision: "rev-1",
    eligible_endpoints: ["codex", "antigravity"],
  };
  const valid = {
    agent_id: "antigravity",
    executor_endpoint_id: "antigravity",
    manager_executor_allocation: allocation,
    upstream_context_history: [{agent_id: "codex", thread_id: "orig-codex-thread"}],
  };
  assert.equal(boundConversationExecutorMatches(row, valid), true);
  assert.equal(boundConversationExecutorMatches(row, {...valid, upstream_context_history: []}), false);
  assert.equal(boundConversationExecutorMatches(row, {
    ...valid,
    manager_executor_allocation: {...allocation, allocation_reason: "configured_preference"},
  }), false);
  assert.equal(boundConversationExecutorMatches({...row, audience: "group"}, valid), false);
  assert.equal(boundConversationExecutorMatches(row, {...valid, executor_endpoint_id: "codex"}), false);

  for (const [configured, migrated] of [["codex", "antigravity"], ["antigravity", "codex"]] as const) {
    const primaryRow = {context_kind: "steward", audience: "owner", executor_endpoint_id: configured};
    const primaryAllocation = {
      schema_version: "manager_executor_allocation_v0",
      selection_policy: "flexible",
      configured_endpoint: migrated,
      executor_endpoint: migrated,
      allocation_reason: "flexible_primary_available",
      configuration_revision: "rev-2",
      eligible_endpoints: [migrated, configured],
    };
    const primaryMigrated = {
      agent_id: migrated,
      executor_endpoint_id: migrated,
      manager_executor_allocation: primaryAllocation,
      upstream_context_history: [{agent_id: configured, thread_id: `orig-${configured}-thread`}],
    };
    assert.equal(boundConversationExecutorMatches(primaryRow, primaryMigrated), true);
    assert.equal(boundConversationExecutorMatches(primaryRow, {
      ...primaryMigrated,
      manager_executor_allocation: {...primaryAllocation, configured_endpoint: configured},
    }), false);
    assert.equal(boundConversationExecutorMatches(primaryRow, {
      ...primaryMigrated,
      manager_executor_allocation: {...primaryAllocation, allocation_reason: "flexible_availability_fallback"},
    }), false);
    assert.equal(boundConversationExecutorMatches(primaryRow, {...primaryMigrated, upstream_context_history: []}), false);
    assert.equal(boundConversationExecutorMatches({...primaryRow, audience: "group"}, primaryMigrated), false);
    assert.equal(boundConversationExecutorMatches(primaryRow, {
      ...primaryMigrated,
      manager_executor_allocation: {...primaryAllocation, selection_policy: "preferred"},
    }), false);
    const directFresh = {
      agent_id: migrated,
      executor_endpoint_id: migrated,
      manager_executor_allocation: {
        ...primaryAllocation,
        available: true,
        executor_endpoint_source: "flexible_pool",
      },
      upstream_context_history: [],
    };
    assert.equal(boundConversationExecutorMatches(primaryRow, directFresh), true);
    assert.equal(boundConversationExecutorMatches(primaryRow, {
      ...directFresh,
      manager_executor_allocation: {...directFresh.manager_executor_allocation, available: false},
    }), false);
    assert.equal(boundConversationExecutorMatches(primaryRow, {
      ...directFresh,
      manager_executor_allocation: {
        ...directFresh.manager_executor_allocation,
        configured_endpoint: configured,
        allocation_reason: "flexible_availability_fallback",
      },
    }), false);
    assert.equal(boundConversationExecutorMatches({...primaryRow, audience: "group"}, directFresh), false);

    const explicitPoolSession = {
      agent_id: migrated,
      executor_endpoint_id: migrated,
      manager_executor_allocation: {
        schema_version: "manager_executor_allocation_v0",
        selection_policy: "flexible",
        configured_endpoint: migrated,
        executor_endpoint: migrated,
        allocation_reason: "user_explicit",
        executor_endpoint_source: "explicit_user_intent",
        available: true,
        configuration_revision: "rev-explicit-1",
        eligible_endpoints: [migrated, configured],
      },
      upstream_context_history: [],
    };
    assert.equal(boundConversationExecutorMatches(primaryRow, explicitPoolSession), true);
    assert.equal(boundConversationExecutorMatches(primaryRow, {
      ...explicitPoolSession,
      manager_executor_allocation: {
        ...explicitPoolSession.manager_executor_allocation,
        configured_endpoint: configured,
      },
    }), true);
    assert.equal(boundConversationExecutorMatches(primaryRow, {
      ...explicitPoolSession,
      manager_executor_allocation: {
        ...explicitPoolSession.manager_executor_allocation,
        available: false,
      },
    }), false);
    assert.equal(boundConversationExecutorMatches(primaryRow, {
      ...explicitPoolSession,
      manager_executor_allocation: {
        ...explicitPoolSession.manager_executor_allocation,
        selection_policy: "preferred",
      },
    }), false);
    assert.equal(boundConversationExecutorMatches({...primaryRow, context_kind: "project"}, explicitPoolSession), false);

    const legacyTopicSession = {
      agent_id: migrated,
      executor_endpoint_id: migrated,
      steward_context: {
        topic_ref: "a".repeat(24),
      },
    };
    assert.equal(boundConversationExecutorMatches(primaryRow, legacyTopicSession), true);
    assert.equal(boundConversationExecutorMatches(primaryRow, {
      agent_id: migrated,
      executor_endpoint_id: migrated,
      steward_context: {},
    }), false);
    assert.equal(boundConversationExecutorMatches(primaryRow, {
      agent_id: migrated,
      executor_endpoint_id: migrated,
      steward_context: {topic_ref: "not-a-hex-topic"},
    }), false);
    assert.equal(boundConversationExecutorMatches(primaryRow, {
      agent_id: "kiro-cli",
      executor_endpoint_id: "kiro-cli",
      steward_context: {topic_ref: "a".repeat(24)},
    }), false);
  }
});
