import assert from "node:assert/strict";
import test from "node:test";

import {EffectRuntimeRequestError} from "../../loopx/control_plane/effect_runtime_errors.ts";
import {evaluateQuotaCliProjectionPolicy} from "../../loopx/control_plane/quota/cli_projection_policy.ts";

test("compact_monitor_poll bounds before/after decisions, interaction contract, and compaction metadata", () => {
  const before = {
    should_run: false,
    normal_delivery_allowed: false,
    recovery_delivery_allowed: false,
    effective_action: "monitor_quiet_skip",
    self_repair_allowed: false,
    capability_repair_allowed: false,
    workspace_repair_allowed: false,
    state: "active",
    safe_bypass_allowed: false,
    safe_bypass_kind: null,
    blocked_action_scope: null,
    quota: {compute: 1.0, window_hours: 24, slot_minutes: 30, spent_slots: 2, allowed_slots: 48},
    selected_todo: {
      todo_id: "todo_mon",
      status: "open",
      text: "Verbose body omitted",
    },
    work_lane_contract: {diagnostic: "huge"},
  };
  const after = {
    ...before,
    should_run: true,
    normal_delivery_allowed: true,
    effective_action: "normal_run",
    interaction_contract: {
      schema_version: "interaction_contract_v0",
      mode: "NOTIFY",
      user_channel: {action_required: false, notify: "NOTIFY", diagnostic: "drop"},
      agent_channel: {must_attempt: true, primary_action: "Run", diagnostic: "drop"},
      cli_channel: {spend_allowed_now: false, spend_after_validation: true, diagnostic: "drop"},
      response_plan: {schema_version: "rp_v0", kind: "k", decision: "d", action_sequence: ["a"], silent_wait_allowed: false, extra: "drop"},
      repository_delivery: {required: true},
      diagnostic: "drop",
    },
  };

  const result = evaluateQuotaCliProjectionPolicy({
    action: "compact_monitor_poll",
    before,
    after,
    has_monitor_event: true,
  });
  assert.equal(result.update_monitor_event_before, true);
  const updates = result.updates as Record<string, Record<string, unknown>>;
  assert.equal((updates.before!.selected_todo as Record<string, unknown>).text, undefined);
  assert.equal((updates.before!.selected_todo as Record<string, unknown>).todo_id, "todo_mon");
  assert.deepEqual(updates.decision_summary!.after, {
    should_run: true,
    effective_action: "normal_run",
    state: "active",
  });
  const ic = updates.after!.interaction_contract as Record<string, Record<string, unknown>>;
  assert.equal(ic.user_channel!.diagnostic, undefined);
  assert.equal(ic.user_channel!.notify, "NOTIFY");
  assert.deepEqual(ic.repository_delivery, {required: true});
  assert.equal(
    ((updates.payload_compaction!.decisions as Record<string, unknown>).schema_version),
    "quota_cli_monitor_poll_decision_compaction_v0",
  );
});

test("compact_should_run_fields compacts goal_boundary, deduplicates warnings, shadows durable actions, and strips content_revision", () => {
  const result = evaluateQuotaCliProjectionPolicy({
    action: "compact_should_run_fields",
    include_todo_summary_detail: false,
    include_goal_boundary_detail: false,
    include_vision_detail: false,
    goal_boundary: {
      checkpointed_boundary_authority: {
        active_count: 2,
        entries: [{id: "a"}, {id: "b"}],
      },
    },
    has_vision_audit: true,
    next_action_projection_warning: {
      active_state_next_action: "Old action",
      latest_run_recommended_action: "Old rec",
      agent_lane_next_action: "Short label",
    },
    has_active_state_next_action: true,
    active_state_next_action: "Old action",
    has_latest_run_recommended_action: true,
    latest_run_recommended_action: "Old rec",
    has_agent_lane_next_action: true,
    agent_lane_next_action: {
      todo_id: "t1",
      text: "Short label",
      title: "Short label",
      content_revision: "sha256:abc",
    },
    goal_route_hint: {
      selected_action_differs_from_durable: true,
      current_agent_next_action: {todo_id: "t1"},
      other_agent_next_actions: [{agent_id: "peer-b"}],
    },
    has_selected_todo: true,
    selected_todo_id: "t1",
  });

  const updates = result.updates as Record<string, Record<string, unknown>>;
  assert.deepEqual(result.remove_keys, [
    "active_state_next_action",
    "latest_run_recommended_action",
  ]);
  const authority = updates.goal_boundary!.checkpointed_boundary_authority as Record<string, unknown>;
  assert.equal("entries" in authority, false);
  assert.equal((authority.payload_compaction as Record<string, unknown>).omitted_entry_count, 2);

  assert.deepEqual(updates.agent_lane_next_action, {todo_id: "t1", text: "Short label"});
  assert.equal(updates.goal_route_hint!.other_agent_next_action_count, 1);
  assert.equal("other_agent_next_actions" in updates.goal_route_hint!, false);
  assert.equal(updates.next_action_projection_warning!.shadowed_by, "$.selected_todo");
  assert.deepEqual(updates.next_action_projection_warning!.projection_refs, {
    agent_lane_next_action: "$.agent_lane_next_action",
  });
  assert.equal(
    (result.vision_audit_compaction as Record<string, unknown>).mode,
    "compact_hot_path",
  );
});

test("compact_should_run_fields still strips content_revision when include_todo_summary_detail is true", () => {
  const result = evaluateQuotaCliProjectionPolicy({
    action: "compact_should_run_fields",
    include_todo_summary_detail: true,
    include_goal_boundary_detail: true,
    include_vision_detail: true,
    agent_lane_next_action: {
      todo_id: "t1",
      text: "Same",
      title: "Same",
      content_revision: "sha256:xyz",
    },
  });
  const updates = result.updates as Record<string, Record<string, unknown>>;
  assert.deepEqual(updates.agent_lane_next_action, {todo_id: "t1", text: "Same", title: "Same"});
  assert.equal("vision_audit_compaction" in result, false);
});

test("unsupported action fails closed with EffectRuntimeRequestError", () => {
  assert.throws(
    () => evaluateQuotaCliProjectionPolicy({action: "unknown_action"}),
    EffectRuntimeRequestError,
  );
});
