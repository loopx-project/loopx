import test from "node:test";
import assert from "node:assert/strict";
import {
  bindStewardManagedActor,
  planStewardMonitor,
} from "../../loopx/control_plane/collaboration/steward_managed_mode.ts";
import {
  normalizeStewardSignalMonitorScope,
  observeStewardSignalMonitor,
} from "../../loopx/control_plane/collaboration/steward_signal_monitor.ts";
import {
  projectStewardMonitorPresets,
} from "../../loopx/control_plane/collaboration/steward_monitor_presets.ts";

function stewardFixture() {
  const id = "a".repeat(24);
  const source = "b".repeat(24);
  const provider = "c".repeat(24);
  const operator = "d".repeat(24);
  const project = "e".repeat(24);
  const sessionId = "1".repeat(32);
  const binding = {
    binding_id: id,
    transport_ref: "steward-app",
    provider_ref: provider,
    operator_ref: operator,
    project_ref: project,
    context_kind: "steward",
    audience: "owner",
    grant: "portfolio_read",
    goal_scope: "all_registered",
    executor_endpoint_id: "codex",
    enabled: true,
  };
  const session = {
    session_id: sessionId,
    goal_id: "loopx-manager",
    agent_id: "codex",
    adapter_kind: "codex_app_server",
    channel_id: `manager.external.native.${id}.${source}`,
    session_mode: "managed_runtime",
    status: "idle",
    active_turn_id: null,
    steward_context: {
      kind: "bound_steward",
      audience: "bound_owner",
      grant: "portfolio_read",
      binding_id: id,
      source_ref: source,
      provider_ref: provider,
      operator_ref: operator,
      project_ref: project,
    },
  };
  const observation = {
    verified: true,
    transport_ref: "steward-app",
    provider_ref: provider,
    operator_ref: operator,
  };
  const goal = {
    goal_id: `steward-agent-${id}`,
    goal_instance_id: "inst-1",
    workspace_path: "/synthetic/steward-workspace",
    creation_operation_id: `steward-managed:${id}:${source}`,
    registered_agents: ["steward"],
  };
  const params = {
    binding,
    session,
    observation,
    workspace_path: "/synthetic/steward-workspace",
    queued_turn_count: 0,
  };
  const actor = bindStewardManagedActor({...params, goal});
  return {
    actor,
    goal,
    planInput: {
      ...params,
      goal,
      goal_active: true,
      binding: {...binding, managed_actor: actor},
      operation: "enable",
      cadence_minutes: 30,
      todos: [] as Record<string, unknown>[],
    },
  };
}

test("normalizeStewardSignalMonitorScope validates and defaults delegation_filter fail-closed", () => {
  const normalized = normalizeStewardSignalMonitorScope({
    schema_version: "steward_signal_monitor_scope_v0",
    include_portfolio: false,
    include_inbox: false,
    delegation_filter: {},
  });
  assert.deepEqual(normalized, {
    schema_version: "steward_signal_monitor_scope_v0",
    include_portfolio: false,
    include_inbox: false,
    delegation_filter: {
      lookback_hours: 72,
      min_ack_stall_hours: 4,
      min_progress_stall_hours: 12,
      max_auto_nudges_per_phase: 1,
      skip_when_owner_user_gate_open: true,
    },
  });

  for (const invalidFilter of [
    {unknown_field: true},
    {lookback_hours: 0},
    {lookback_hours: -5},
    {lookback_hours: 999},
    {min_ack_stall_hours: Number.NaN},
    {min_progress_stall_hours: "6"},
    {max_auto_nudges_per_phase: 0},
    {max_auto_nudges_per_phase: 1.5},
    {skip_when_owner_user_gate_open: "yes"},
  ]) {
    assert.throws(() => normalizeStewardSignalMonitorScope({
      schema_version: "steward_signal_monitor_scope_v0",
      include_portfolio: false,
      include_inbox: false,
      delegation_filter: invalidFilter,
    }));
  }
});

test("observeStewardSignalMonitor delegation_filter buckets 4 states, stabilizes hashes across clocks, and honors user_gate and circuit breaker", () => {
  const scope = {
    schema_version: "steward_signal_monitor_scope_v0",
    include_portfolio: false,
    include_inbox: false,
    delegation_filter: {
      lookback_hours: 72,
      min_ack_stall_hours: 2,
      min_progress_stall_hours: 6,
    },
  };
  const baseDelivery = {
    request_id: "1".repeat(64),
    goal_id: "demo-goal-alpha",
    agent_id: "worker-alpha",
    delivery: {status: "delivered", at: "2026-12-08T10:00:00Z"},
    read: {status: "not_recorded", at: null},
    decision: {status: "not_recorded", at: null},
    return_replies: [],
    linked_todos: [],
  };

  // T+1h: still active_healthy; initial baseline with no actionable items stays quiet (0 model calls).
  const tick1 = observeStewardSignalMonitor({
    signal_scope: scope,
    previous_hash: null,
    observed_at: "2026-12-08T11:00:00Z",
    delegation_snapshot: {
      status: "ok",
      observed_at: "2026-12-08T11:00:00Z",
      collected_at: "2026-12-08T11:00:00Z",
      snapshot_id: "snap-1",
      coverage: {scan_complete: true, unreadable: 0},
      items: [baseDelivery],
    },
  });
  assert.equal(tick1.observation_incomplete, false);
  assert.equal(tick1.material_change, false);
  assert.equal((tick1.delegation_summary as Record<string, unknown>).active_healthy_count, 1);

  // T+1h59m59s: clock advances, collection metadata changes, still active_healthy -> identical hash, 0 model calls.
  const tick2 = observeStewardSignalMonitor({
    signal_scope: scope,
    previous_hash: tick1.result_hash,
    observed_at: "2026-12-08T11:59:59Z",
    delegation_snapshot: {
      status: "ok",
      observed_at: "2026-12-08T11:59:59Z",
      collected_at: "2026-12-08T11:59:59Z",
      snapshot_id: "snap-2",
      age_seconds: 99,
      coverage: {scan_complete: true, unreadable: 0},
      items: [baseDelivery],
    },
  });
  assert.equal(tick2.result_hash, tick1.result_hash);
  assert.equal(tick2.material_change, false);

  // T+2h00m00s: crosses min_ack_stall_hours -> stalled_unacknowledged, triggers material_change=true.
  const tick3 = observeStewardSignalMonitor({
    signal_scope: scope,
    previous_hash: tick2.result_hash,
    observed_at: "2026-12-08T12:00:00Z",
    delegation_snapshot: {
      status: "ok",
      observed_at: "2026-12-08T12:00:00Z",
      coverage: {scan_complete: true, unreadable: 0},
      items: [baseDelivery],
    },
  });
  assert.equal(tick3.material_change, true);
  assert.notEqual(tick3.result_hash, tick2.result_hash);
  const ackBucket = (tick3.delegation_buckets as Record<string, Record<string, unknown>[]>).stalled_unacknowledged;
  assert.equal(ackBucket.length, 1);
  assert.equal(ackBucket[0].stall_phase, "unacknowledged");
  assert.equal(ackBucket[0].auto_nudge_eligible, true);
  assert.equal(ackBucket[0].max_auto_nudges_per_phase, 1);

  // T+3h: remains stalled_unacknowledged -> identical hash, no duplicate wakeup.
  const tick4 = observeStewardSignalMonitor({
    signal_scope: scope,
    previous_hash: tick3.result_hash,
    observed_at: "2026-12-08T13:00:00Z",
    delegation_snapshot: {
      status: "ok",
      observed_at: "2026-12-08T13:00:00Z",
      coverage: {scan_complete: true, unreadable: 0},
      items: [baseDelivery],
    },
  });
  assert.equal(tick4.result_hash, tick3.result_hash);
  assert.equal(tick4.material_change, false);

  // Circuit breaker: once 1 automatic nudge was sent in the unacknowledged phase, auto_nudge_eligible flips false.
  const nudgedOnce = observeStewardSignalMonitor({
    signal_scope: scope,
    previous_hash: tick4.result_hash,
    observed_at: "2026-12-08T13:30:00Z",
    delegation_snapshot: {
      status: "ok",
      observed_at: "2026-12-08T13:30:00Z",
      coverage: {scan_complete: true, unreadable: 0},
      items: [{...baseDelivery, auto_nudge_counts: {unacknowledged: 1}}],
    },
  });
  const nudgedItem = (nudgedOnce.delegation_buckets as Record<string, Record<string, unknown>[]>).stalled_unacknowledged[0];
  assert.equal(nudgedItem.auto_nudge_eligible, false);
  assert.equal(nudgedItem.skip_reason, "max_auto_nudges_reached");

  // Adopted item: at +4h active_healthy; at +6h WITHOUT user_gate -> stalled_in_flight -> material_change=true.
  const adopted = {
    ...baseDelivery,
    read: {status: "supplied_to_receiver", at: "2026-12-08T10:15:00Z"},
    decision: {status: "adopt", at: "2026-12-08T10:30:00Z"},
  };
  const adoptedHealthy = observeStewardSignalMonitor({
    signal_scope: scope,
    previous_hash: null,
    observed_at: "2026-12-08T14:30:00Z",
    delegation_snapshot: {
      status: "ok",
      observed_at: "2026-12-08T14:30:00Z",
      coverage: {scan_complete: true, unreadable: 0},
      items: [adopted],
    },
  });
  assert.equal((adoptedHealthy.delegation_summary as Record<string, unknown>).active_healthy_count, 1);

  const adoptedStalled = observeStewardSignalMonitor({
    signal_scope: scope,
    previous_hash: adoptedHealthy.result_hash,
    observed_at: "2026-12-08T16:30:00Z",
    delegation_snapshot: {
      status: "ok",
      observed_at: "2026-12-08T16:30:00Z",
      coverage: {scan_complete: true, unreadable: 0},
      items: [adopted],
    },
  });
  assert.equal(adoptedStalled.material_change, true);
  const flightBucket = (adoptedStalled.delegation_buckets as Record<string, Record<string, unknown>[]>).stalled_in_flight;
  assert.equal(flightBucket.length, 1);
  assert.equal(flightBucket[0].stall_phase, "in_flight");
  assert.equal(flightBucket[0].auto_nudge_eligible, true);

  // Owner user_gate exemption: adopted >=6h with open user_gate stays active_healthy and does NOT wakeup when crossing 6h.
  const gatedItem = {
    ...adopted,
    linked_todos: [{todo_id: "todo_gate_1", status: "open", task_class: "user_action", role: "user"}],
  };
  const gatedBefore6h = observeStewardSignalMonitor({
    signal_scope: scope,
    previous_hash: null,
    observed_at: "2026-12-08T14:30:00Z",
    delegation_snapshot: {
      status: "ok",
      observed_at: "2026-12-08T14:30:00Z",
      coverage: {scan_complete: true, unreadable: 0},
      items: [gatedItem],
    },
  });
  const gatedAfter6h = observeStewardSignalMonitor({
    signal_scope: scope,
    previous_hash: gatedBefore6h.result_hash,
    observed_at: "2026-12-08T18:30:00Z",
    delegation_snapshot: {
      status: "ok",
      observed_at: "2026-12-08T18:30:00Z",
      coverage: {scan_complete: true, unreadable: 0},
      items: [gatedItem],
    },
  });
  assert.equal(gatedAfter6h.result_hash, gatedBefore6h.result_hash);
  assert.equal(gatedAfter6h.material_change, false);
  const gatedBuckets = gatedAfter6h.delegation_buckets as Record<string, Record<string, unknown>[]>;
  assert.equal(gatedBuckets.stalled_in_flight.length, 0);
  assert.equal(gatedBuckets.active_healthy.length, 1);
  assert.equal(gatedBuckets.active_healthy[0].waiting_on_owner_user_gate, true);
  assert.equal(gatedBuckets.active_healthy[0].skip_reason, "owner_user_gate_open");

  // New conclusion reply within 72h transitions to newly_concluded -> material_change=true.
  const concluded = observeStewardSignalMonitor({
    signal_scope: scope,
    previous_hash: adoptedStalled.result_hash,
    observed_at: "2026-12-08T17:00:00Z",
    delegation_snapshot: {
      status: "ok",
      observed_at: "2026-12-08T17:00:00Z",
      coverage: {scan_complete: true, unreadable: 0},
      items: [{
        ...adopted,
        inbox_state: "concluded",
        return_replies: [{phase: "conclusion", result_key: "res-1", recorded_at: "2026-12-08T16:50:00Z"}],
      }],
    },
  });
  assert.equal(concluded.material_change, true);
  assert.equal((concluded.delegation_summary as Record<string, unknown>).newly_concluded_count, 1);
  assert.equal((concluded.delegation_summary as Record<string, unknown>).stalled_in_flight_count, 0);

  // Concluded item older than 72h lookback ages out cleanly.
  const agedOut = observeStewardSignalMonitor({
    signal_scope: scope,
    previous_hash: concluded.result_hash,
    observed_at: "2026-12-12T00:00:00Z",
    delegation_snapshot: {
      status: "ok",
      observed_at: "2026-12-12T00:00:00Z",
      coverage: {scan_complete: true, unreadable: 0},
      items: [{
        ...adopted,
        inbox_state: "concluded",
        return_replies: [{phase: "conclusion", result_key: "res-1", recorded_at: "2026-12-08T16:50:00Z"}],
      }],
    },
  });
  assert.equal((agedOut.delegation_summary as Record<string, unknown>).total_tracked, 0);
});

test("observeStewardSignalMonitor fails closed on transient delegation snapshot errors", () => {
  const scope = {
    schema_version: "steward_signal_monitor_scope_v0",
    include_portfolio: false,
    include_inbox: false,
    delegation_filter: {},
  };
  const previousHash = "sha256:" + "9".repeat(64);
  for (const badSnapshot of [
    null,
    {status: "unavailable", items: []},
    {status: "ok", truncated: true, items: []},
    {status: "ok", coverage: {scan_complete: false, unreadable: 0}, items: []},
    {status: "ok", coverage: {scan_complete: true, unreadable: 1}, items: []},
  ]) {
    const res = observeStewardSignalMonitor({
      signal_scope: scope,
      previous_hash: previousHash,
      observed_at: "2026-12-08T12:00:00Z",
      delegation_snapshot: badSnapshot,
    });
    assert.equal(res.observation_incomplete, true);
    assert.equal(res.material_change, false);
    assert.equal(res.result_hash, previousHash);
  }
});

test("planStewardMonitor standard 3-preset catalog derives dynamic GitHub repos, skips silently when empty, honors 30..10080 bounds, and isolates custom monitors", () => {
  const {planInput, actor} = stewardFixture();

  // Case 1: enable_standard_presets=true with top-level cadence_minutes=30 still assigns 120 / 120 / 1440 defaults to new presets.
  const fullPlan = planStewardMonitor({
    ...planInput,
    cadence_minutes: 30,
    enable_standard_presets: true,
    authorized_goals: [
      {goal_id: "alpha", status: "active", activation_state: "active", task_repository: "git:github.com/acme/alpha", github_authors: ["BotA"]},
      {goal_id: "beta", status: "active", activation_state: "active", github_repository: "acme/beta"},
      {goal_id: "stopped-goal", status: "active", activation_state: "stopped", github_repository: "acme/stopped"},
      {goal_id: actor.goal_id, status: "active", activation_state: "active", github_repository: "acme/self-ignored"},
    ],
  });
  assert.equal(fullPlan.target_key, "steward-portfolio-watch");
  const presets = fullPlan.presets as Record<string, unknown>[];
  assert.deepEqual(presets.map((p) => p.preset_id), [
    "steward-portfolio-watch",
    "steward-delegation-followthrough",
    "steward-stalled-pr-followthrough",
  ]);
  assert.deepEqual(presets.map((p) => p.default_enabled), [true, false, true]);
  assert.deepEqual(presets.map((p) => p.cadence_minutes), [120, 120, 1440]);
  assert.deepEqual(presets.map((p) => p.planned_action), ["enable", "skip", "enable"]);
  const delegPreset = presets[1];
  assert.deepEqual(
    (delegPreset.signal_scope as Record<string, unknown>).delegation_filter,
    {
      lookback_hours: 72,
      min_ack_stall_hours: 4,
      min_progress_stall_hours: 12,
      max_auto_nudges_per_phase: 1,
      skip_when_owner_user_gate_open: true,
    },
  );
  const prPreset = presets[2];
  assert.deepEqual(prPreset.dynamic_repositories, ["acme/alpha", "acme/beta"]);
  assert.deepEqual((prPreset.signal_scope as Record<string, unknown>).repositories, ["acme/alpha", "acme/beta"]);
  assert.equal(((prPreset.signal_scope as Record<string, unknown>).pr_filter as Record<string, unknown>).min_stalled_hours, 12);
  assert.deepEqual(((prPreset.signal_scope as Record<string, unknown>).pr_filter as Record<string, unknown>).authors, ["bota"]);

  // Case 2: zero authorized GitHub repos -> steward-stalled-pr-followthrough silently skips without error.
  const noRepoPlan = planStewardMonitor({
    ...planInput,
    enable_standard_presets: true,
    authorized_goals: [{goal_id: "local-only", status: "active", activation_state: "active"}],
  });
  const noRepoPresets = noRepoPlan.presets as Record<string, unknown>[];
  assert.equal(noRepoPresets[0].planned_action, "enable");
  assert.equal(noRepoPresets[1].planned_action, "skip");
  assert.equal(noRepoPresets[2].planned_action, "skip");
  assert.equal(noRepoPresets[2].skipped_reason, "no_authorized_github_repositories");
  assert.equal(noRepoPresets[2].signal_scope, null);

  // Case 3: unchecking a single preset pauses ONLY that preset; enabling without item cadence retains existing Todo cadence; custom monitors stay untouched.
  const existingTodos = [
    {todo_id: "todo_p", task_class: "continuous_monitor", target_key: "steward-portfolio-watch", watch_only: true, claimed_by: "steward", status: "open", cadence: "90m"},
    {todo_id: "todo_d", task_class: "continuous_monitor", target_key: "steward-delegation-followthrough", claimed_by: "steward", status: "open", cadence: "720m"},
    {todo_id: "todo_custom", task_class: "continuous_monitor", target_key: "custom-user-signal", claimed_by: "steward", status: "open", cadence: "60m"},
  ];
  const retainCadencePlan = planStewardMonitor({
    ...planInput,
    cadence_minutes: 30,
    todos: existingTodos,
    enable_standard_presets: true,
    authorized_goals: [{goal_id: "alpha", status: "active", github_repository: "acme/alpha"}],
  });
  assert.deepEqual(
    (retainCadencePlan.presets as Record<string, unknown>[]).map((p) => p.cadence_minutes),
    [90, 720, 1440],
  );
  assert.equal((retainCadencePlan.presets as Record<string, unknown>[])[1].planned_action, "keep");
  const pausedPlan = planStewardMonitor({
    ...planInput,
    todos: [{...existingTodos[1], status: "blocked", cadence: "360m"}],
    enable_standard_presets: true,
  });
  const paused = (pausedPlan.presets as Record<string, unknown>[])[1];
  assert.equal(paused.planned_action, "keep");
  assert.equal(paused.cadence_minutes, 360);
  const resumeRetainPlan = planStewardMonitor({
    ...planInput,
    cadence_minutes: 30,
    todos: existingTodos,
    presets: [{preset_id: "steward-portfolio-watch", enabled: true}],
  });
  assert.equal((resumeRetainPlan.presets as Record<string, unknown>[])[0].cadence_minutes, 90);

  // Legacy single-monitor call with explicit cadence_minutes=45 keeps backward compatibility.
  const legacyPlan = planStewardMonitor({
    ...planInput,
    cadence_minutes: 45,
    todos: existingTodos,
  });
  assert.equal(legacyPlan.cadence_minutes, 45);
  assert.equal((legacyPlan.presets as Record<string, unknown>[])[0].cadence_minutes, 45);

  const pauseOnePlan = planStewardMonitor({
    ...planInput,
    todos: existingTodos,
    presets: [{preset_id: "steward-delegation-followthrough", enabled: false}],
  });
  const pauseOnePresets = pauseOnePlan.presets as Record<string, unknown>[];
  assert.equal(pauseOnePresets[0].planned_action, "keep");
  assert.equal(pauseOnePresets[1].planned_action, "pause");
  assert.equal(pauseOnePresets[2].planned_action, "keep");

  // Case 4: cadence range 30..10080 (up to 7d) accepted for both top-level and per-preset settings.
  const slowPlan = planStewardMonitor({
    ...planInput,
    cadence_minutes: 10080,
    presets: [
      {preset_id: "steward-stalled-pr-followthrough", enabled: true, cadence_minutes: 4320},
      {preset_id: "steward-delegation-followthrough", enabled: true, cadence_minutes: 10080},
    ],
    authorized_goals: [{goal_id: "alpha", status: "active", github_repository: "acme/alpha"}],
  });
  assert.equal((slowPlan.presets as Record<string, unknown>[])[1].cadence_minutes, 10080);
  assert.equal((slowPlan.presets as Record<string, unknown>[])[2].cadence_minutes, 4320);

  // Projection reports live preset statuses without claiming custom monitors.
  const projected = projectStewardMonitorPresets({
    actor,
    todos: existingTodos,
    authorized_goals: [{goal_id: "alpha", status: "active", github_repository: "acme/alpha"}],
  });
  const projRows = projected.presets as Record<string, unknown>[];
  assert.equal(projRows.length, 3);
  assert.equal(projRows[0].enabled, true);
  assert.equal(projRows[1].enabled, true);
  assert.equal(projRows[2].enabled, false);
  assert.equal(projRows[2].available, true);

  // Fail-closed validation on invalid preset payloads and out-of-range cadences (<30 or >10080).
  assert.throws(() => planStewardMonitor({...planInput, cadence_minutes: 29}));
  assert.throws(() => planStewardMonitor({...planInput, cadence_minutes: 10081}));
  assert.throws(() => planStewardMonitor({...planInput, presets: [{preset_id: "unknown-preset", enabled: true}]}));
  assert.throws(() => planStewardMonitor({...planInput, presets: [{preset_id: "steward-portfolio-watch", enabled: true, cadence_minutes: 29}]}));
  assert.throws(() => planStewardMonitor({...planInput, presets: [{preset_id: "steward-stalled-pr-followthrough", enabled: true, cadence_minutes: 10081}]}));
});

test("observeStewardSignalMonitor keeps partial conclusion with remaining_work open and counts it as progress", () => {
  const scope = {
    schema_version: "steward_signal_monitor_scope_v0",
    include_portfolio: false,
    include_inbox: false,
    delegation_filter: {
      lookback_hours: 72,
      min_ack_stall_hours: 4,
      min_progress_stall_hours: 12,
      max_auto_nudges_per_phase: 1,
      skip_when_owner_user_gate_open: true,
    },
  };
  const partialDelegation = {
    request_id: "req-partial-conclusion",
    goal_id: "goal-alpha",
    agent_id: "worker-a",
    request_revision: 1,
    delivery: {status: "delivered", at: "2026-12-08T00:00:00Z"},
    read: {status: "recorded", at: "2026-12-08T00:05:00Z"},
    decision: {status: "adopt", at: "2026-12-08T00:10:00Z"},
    inbox_state: "awaiting_conclusion",
    agenda: {step: "await_peer_result"},
    remaining_work: {summary: "Wave 3 move pending Track A merge", resume_when: "Track A merged"},
    return_replies: [
      {
        phase: "conclusion",
        result_key: "conclusion-00000001",
        request_revision: 1,
        recorded_at: "2026-12-08T10:00:00Z",
        remaining_work: {summary: "Wave 3 move pending Track A merge"},
      },
    ],
  };

  // 1. 5h after the partial conclusion (14h50m after adopt): progress clock uses the partial
  //    conclusion timestamp, so the request stays active_healthy — NOT newly_concluded and NOT stalled,
  //    while surfacing once via interim_conclusions so the Steward sees the milestone + remaining_work.
  const afterPartial = observeStewardSignalMonitor({
    signal_scope: scope,
    previous_hash: null,
    observed_at: "2026-12-08T15:00:00Z",
    delegation_snapshot: {
      status: "ok",
      observed_at: "2026-12-08T15:00:00Z",
      coverage: {scan_complete: true, unreadable: 0},
      items: [{
        ...partialDelegation,
        linked_todos: [
          {todo_id: "todo_open_1", status: "open"},
          {todo_id: "todo_done_1", status: "done"},
        ],
        evidence_refs: ["ev-partial-1"],
      }],
    },
  });
  const s1 = afterPartial.delegation_summary as Record<string, unknown>;
  assert.equal(s1.newly_concluded_count, 0);
  assert.equal(s1.active_healthy_count, 1);
  assert.equal(s1.interim_conclusion_count, 1);
  assert.equal(s1.stalled_in_flight_count, 0);
  assert.equal(afterPartial.material_change, true);
  const partialRow = (afterPartial.delegation_buckets as Record<string, Record<string, unknown>[]>).active_healthy[0];
  assert.equal(partialRow.has_remaining_work, true);
  assert.deepEqual(partialRow.conclusion_keys, ["conclusion:conclusion-00000001:1"]);
  assert.deepEqual(partialRow.linked_todo_ids, ["todo_open_1", "todo_done_1"]);
  assert.deepEqual(partialRow.open_linked_todo_ids, ["todo_open_1"]);
  assert.deepEqual(partialRow.evidence_refs, ["ev-partial-1"]);

  // 1b. Subsequent poll before stall with identical interim conclusion stays hash-stable (0 duplicate wakeups).
  const afterPartialRepeat = observeStewardSignalMonitor({
    signal_scope: scope,
    previous_hash: afterPartial.result_hash,
    observed_at: "2026-12-08T17:00:00Z",
    delegation_snapshot: {
      status: "ok",
      observed_at: "2026-12-08T17:00:00Z",
      coverage: {scan_complete: true, unreadable: 0},
      items: [{
        ...partialDelegation,
        linked_todos: [
          {todo_id: "todo_open_1", status: "open"},
          {todo_id: "todo_done_1", status: "done"},
        ],
        evidence_refs: ["ev-partial-1"],
      }],
    },
  });
  assert.equal(afterPartialRepeat.result_hash, afterPartial.result_hash);
  assert.equal(afterPartialRepeat.material_change, false);

  // 2. 13h after the partial conclusion (>=12h threshold): still open, now transitions to stalled_in_flight.
  const laterStalled = observeStewardSignalMonitor({
    signal_scope: scope,
    previous_hash: afterPartial.result_hash,
    observed_at: "2026-12-08T23:00:00Z",
    delegation_snapshot: {
      status: "ok",
      observed_at: "2026-12-08T23:00:00Z",
      coverage: {scan_complete: true, unreadable: 0},
      items: [partialDelegation],
    },
  });
  const s2 = laterStalled.delegation_summary as Record<string, unknown>;
  assert.equal(s2.newly_concluded_count, 0);
  assert.equal(s2.interim_conclusion_count, 0);
  assert.equal(s2.stalled_in_flight_count, 1);
  assert.equal(laterStalled.material_change, true);

  // 3. Final conclusion settles the Inbox (inbox_state='settled', remaining_work absent) -> newly_concluded
  //    while still exposing open_linked_todo_ids and evidence_refs so Steward can verify acceptance gaps.
  const finalSettled = observeStewardSignalMonitor({
    signal_scope: scope,
    previous_hash: laterStalled.result_hash,
    observed_at: "2026-12-09T01:00:00Z",
    delegation_snapshot: {
      status: "ok",
      observed_at: "2026-12-09T01:00:00Z",
      coverage: {scan_complete: true, unreadable: 0},
      items: [{
        ...partialDelegation,
        inbox_state: "settled",
        agenda: {step: "done"},
        remaining_work: undefined,
        linked_todos: [
          {todo_id: "todo_open_1", status: "open", title: "private title"},
          {todo_id: "todo_done_1", status: "completed"},
        ],
        evidence_refs: ["ev-final-1"],
        return_replies: [
          ...partialDelegation.return_replies,
          {
            phase: "conclusion",
            result_key: "conclusion-final",
            request_revision: 1,
            recorded_at: "2026-12-09T00:30:00Z",
          },
        ],
      }],
    },
  });
  const s3 = finalSettled.delegation_summary as Record<string, unknown>;
  assert.equal(s3.newly_concluded_count, 1);
  assert.equal(s3.stalled_in_flight_count, 0);
  const concludedRow = (finalSettled.delegation_buckets as Record<string, Record<string, unknown>[]>).newly_concluded[0];
  assert.equal(concludedRow.has_remaining_work, false);
  assert.deepEqual(concludedRow.linked_todo_ids, ["todo_open_1", "todo_done_1"]);
  assert.deepEqual(concludedRow.open_linked_todo_ids, ["todo_open_1"]);
  assert.deepEqual(concludedRow.evidence_refs, ["ev-final-1"]);
  assert.doesNotMatch(JSON.stringify(finalSettled), /private/);
});


test("delegation follow-through respects current work, missing receipts, gated requests and prior revisions", () => {
  const current = {
    request_id: "c".repeat(64), goal_id: "cart", agent_id: "worker", request_revision: 1,
    delivery: {at: "2026-12-04T01:00:00Z"}, decision: {status: "adopt", at: "2026-12-04T01:30:00Z"},
  };
  const inspect = (items: unknown[], previous_hash?: unknown) => observeStewardSignalMonitor({
    signal_scope: {schema_version: "steward_signal_monitor_scope_v0", include_portfolio: false, include_inbox: false, delegation_filter: {}},
    delegation_snapshot: {items}, observed_at: "2026-12-05T06:00:00Z", previous_hash,
  });
  const revised = {...current, decision: {}, request_revision: 2};
  for (const revision_created_at of [undefined, "invalid", "2026-12-04T00:59:59Z", "2026-12-05T06:00:01Z"]) {
    const gap = inspect([{...revised, request_control: {revision_created_at}}]);
    assert.equal(gap.observation_incomplete, true);
    assert.equal(gap.material_change, false);
  }
  const revisedAt = (revision_created_at: string) => inspect([{...revised, request_control: {revision_created_at}}]);
  assert.equal(revisedAt("2026-12-05T02:00:01Z").material_change, false);
  assert.equal(revisedAt("2026-12-05T02:00:00Z").material_change, true);
  const fresh = {...current, linked_activity: ["2026-12-05T05:00:00Z"]};
  const prior = inspect([current]);
  assert.equal(prior.material_change, true);
  assert.equal(inspect([fresh], prior.result_hash).material_change, false);
  assert.equal(inspect([{...fresh, request_revision: 2, return_replies: [
    {phase: "conclusion", request_revision: 1, recorded_at: "2026-12-05T05:00:00Z"},
  ]}]).material_change, true);
  for (const gap of [{agent_id: ""}, {evidence_unavailable: true}, {inbox_state: "receipt_unavailable"},
    {decision: {status: "adopt"}}, {linked_todos: [{status: "unknown"}]}]) {
    const result = inspect([{...current, ...gap}], prior.result_hash);
    assert.equal(result.observation_incomplete, true);
    assert.equal(result.result_hash, prior.result_hash);
    assert.equal(result.material_change, false);
  }
  const waiting = {...current, inbox_state: "settled", agenda: {step: "await_return_delivery"}};
  assert.equal(inspect([waiting]).observation_incomplete, true);
  const inTransit = inspect([{...waiting, return_replies: [
    {phase: "conclusion", request_revision: 1, status: "queued"},
  ]}]);
  assert.equal(inTransit.observation_incomplete, false);
  assert.equal(inTransit.material_change, false);
  const transit = inTransit.delegation_buckets as Record<string, Record<string, unknown>[]>;
  assert.equal(transit.active_healthy[0].auto_nudge_eligible, false);
  assert.equal(transit.newly_concluded.length, 0);
  const mixed = inspect([
    {...waiting, request_id: "e".repeat(64)},
    {...current, linked_todos: [{todo_id: "cart-1", status: "open", title: "private title"}],
      evidence_refs: ["ref-1"], remaining_work: {summary: "private details"}},
  ]);
  assert.equal(mixed.material_change, true);
  const buckets = mixed.delegation_buckets as Record<string, Record<string, unknown>[]>;
  assert.equal((mixed.delegation_summary as Record<string, unknown>).unknown_count, 1);
  assert.equal(buckets.newly_concluded.length, 0);
  assert.equal(buckets.stalled_in_flight.length, 1);
  assert.equal(buckets.stalled_in_flight[0].has_remaining_work, true);
  assert.deepEqual(buckets.stalled_in_flight[0].linked_todo_ids, ["cart-1"]);
  assert.deepEqual(buckets.stalled_in_flight[0].evidence_refs, ["ref-1"]);
  assert.doesNotMatch(JSON.stringify(mixed), /private/);
  const gated = {...current, owner_user_gate_open: true};
  assert.equal(inspect([gated]).material_change, false);
  assert.equal(inspect([current, {...gated, request_id: "d".repeat(64)}], prior.result_hash).material_change, false);
});

test("a scoped owner decision blocks only its recipient and a saved reminder is not sent again", () => {
  const row = {request_id: "a".repeat(64), goal_id: "site", agent_id: "writer", delivery: {at: "2026-06-01T03:00:00Z"}};
  const result = observeStewardSignalMonitor({
    signal_scope: {schema_version: "steward_signal_monitor_scope_v0", include_portfolio: false, include_inbox: false,
      delegation_filter: {max_auto_nudges_per_phase: 3}},
    observed_at: "2026-06-01T09:00:00Z",
    delegation_snapshot: {goals: [{goal_id: "site", attention: [
      {role: "user", task_class: "user_action", status: "open"},
      {role: "user", task_class: "user_gate", status: "open", blocks_agent: "reviewer"},
    ]}], items: [row, {...row, request_id: "b".repeat(64), agent_id: "reviewer"},
      {...row, request_id: "c".repeat(64), agent_id: "editor", followup_key: "c".repeat(64) + ".1.unacknowledged"}]},
  });
  const buckets = result.delegation_buckets as Record<string, Record<string, unknown>[]>;
  assert.deepEqual(buckets.stalled_unacknowledged.filter(item => item.auto_nudge_eligible).map(item => item.agent_id), ["writer"]);
});
