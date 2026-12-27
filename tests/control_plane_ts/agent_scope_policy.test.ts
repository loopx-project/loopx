import assert from "node:assert/strict";
import test from "node:test";

import {
  compactScopeActionText,
  evaluateAgentScopePolicy,
  sortedClaimants,
} from "../../loopx/control_plane/agents/agent_scope_policy.ts";
import {
  createEffectRuntimeHandlers,
  dispatchEffectRuntimeMethod,
} from "../../loopx/control_plane/effect_runtime_handlers.ts";

const handlers = createEffectRuntimeHandlers({
  fingerprint: "test-agent-scope-policy",
  requestShutdown: () => undefined,
});

function todo(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    schema_version: "todo_item_v0",
    todo_id: "todo_default",
    index: 1,
    role: "agent",
    task_class: "advancement_task",
    status: "open",
    done: false,
    text: "Default advancement task",
    ...overrides,
  };
}

test("fail-closed rejection for unsupported or missing actions", async () => {
  for (const action of ["", "unknown_action", "legacy.override", 42, null, undefined]) {
    assert.throws(
      () => evaluateAgentScopePolicy({action}),
      /unsupported agent scope policy action/,
    );
    await assert.rejects(
      dispatchEffectRuntimeMethod(handlers, "agents.scope.evaluate", {action}),
      /unsupported agent scope policy action/,
    );
  }
});

test("compactScopeActionText truncates by Unicode code points without splitting surrogates", () => {
  const sample = `${"a".repeat(8)}\u{20BB7}xy`; // 11 code points, 12 UTF-16 code units
  assert.equal(compactScopeActionText(sample, 11), sample);
  assert.equal(compactScopeActionText(`${sample}zw`, 12), `${"a".repeat(8)}\u{20BB7}...`);
  assert.equal(compactScopeActionText("  hello\t\n  world  ", 220), "hello world");
  assert.equal(compactScopeActionText("   ", 220), null);
  assert.equal(compactScopeActionText(null, 220), null);
});

test("sortedClaimants sorts uniquely by Unicode code point and honors excluded_agent", () => {
  const items = [
    todo({claimed_by: "peer-z", excluded_agents: ["peer-a"]}),
    todo({claimed_by: "peer-b"}),
    todo({claimed_by: "peer-a", excluded_agents: ["peer-a"]}),
    todo({claimed_by: "peer-b", excluded_agents: ["peer-a"]}),
    todo({claimed_by: null}),
  ];
  assert.deepEqual(sortedClaimants(items), ["peer-a", "peer-b", "peer-z"]);
  assert.deepEqual(sortedClaimants(items, "peer-a"), ["peer-a", "peer-b", "peer-z"]);
  assert.deepEqual(sortedClaimants(items, "peer-c"), []);
});

test("scoped_user_gate_fallback selects independent fallback and respects scope exclusions", async () => {
  const gated = todo({
    todo_id: "todo_gated",
    index: 1,
    claimed_by: "peer-a",
    action_kind: "publish_release",
    text: "[P0] Publish release",
  });
  const excluded = todo({
    todo_id: "todo_excluded",
    index: 2,
    excluded_agents: ["peer-a"],
    action_kind: "docs_cleanup",
    text: "[P1] Excluded cleanup",
  });
  const boundOther = todo({
    todo_id: "todo_bound_other",
    index: 3,
    bound_agent: "peer-b",
    action_kind: "docs_cleanup",
    text: "[P1] Bound to peer-b",
  });
  const fallback = todo({
    todo_id: "todo_fallback",
    index: 4,
    claimed_by: "peer-a",
    action_kind: "docs_cleanup",
    text: "[P1] Safe docs cleanup",
  });
  const userGate = todo({
    todo_id: "todo_gate",
    role: "user",
    task_class: "user_gate",
    blocks_agent: "peer-a",
    action_kind: "publish_release",
    unblocks_todo_id: "todo_gated",
    text: "Approve release publish",
  });

  const response = (await dispatchEffectRuntimeMethod(handlers, "agents.scope.evaluate", {
    action: "scoped_user_gate_fallback",
    user_todo_summary: {gate_open_items: [userGate]},
    agent_todo_summary: {
      executable_backlog_items: [gated, excluded, boundOther, fallback],
      claim_scope: {agent_id: "peer-a"},
    },
    allow_unrelated_gate: false,
    monitor_debt_backoff_active: false,
  })) as {result: Record<string, unknown> | null};

  assert.ok(response.result);
  assert.equal(response.result.schema_version, "scoped_user_gate_fallback_v0");
  assert.equal((response.result.selected_executable as Record<string, unknown>).todo_id, "todo_fallback");
  assert.equal((response.result.blocked_user_gate as Record<string, unknown>).todo_id, "todo_gate");
  assert.deepEqual(
    (response.result.blocked_agent_items as Record<string, unknown>[]).map((r) => r.todo_id),
    ["todo_gated"],
  );
});

test("agent_scoped_user_todo_override covers user_gate, user_action, and guards", () => {
  const identity = {agent_id: "peer-a", agent_model: "peer_v1"};
  const agentSummary = {
    first_executable_items: [
      todo({todo_id: "todo_work", claimed_by: "peer-a", text: "Advance local slice"}),
    ],
  };

  const gateOverride = evaluateAgentScopePolicy({
    action: "agent_scoped_user_todo_override",
    state: "operator_gate",
    item: {goal_id: "g1"},
    user_todo_summary: {open_count: 0, other_agent_scoped_open_count: 2},
    agent_todo_summary: agentSummary,
    agent_identity: identity,
  }).result as Record<string, unknown>;
  assert.equal(gateOverride.kind, "agent_scoped_user_gate_override");
  assert.equal(gateOverride.to_state, "eligible");
  assert.equal(gateOverride.selected_action, "Advance local slice");

  const actionWaitOverride = evaluateAgentScopePolicy({
    action: "agent_scoped_user_todo_override",
    state: "operator_gate",
    item: {goal_id: "g1"},
    user_todo_summary: {open_count: 0, other_agent_bound_user_action_open_count: 1},
    agent_todo_summary: {first_executable_items: []},
    agent_identity: identity,
  }).result as Record<string, unknown>;
  assert.equal(actionWaitOverride.kind, "agent_scoped_user_action_override");
  assert.equal(actionWaitOverride.to_state, "waiting");
  assert.equal(Object.hasOwn(actionWaitOverride, "selected_action"), false);

  const guarded = evaluateAgentScopePolicy({
    action: "agent_scoped_user_todo_override",
    state: "operator_gate",
    item: {goal_id: "g1", operator_question: "Need confirmation"},
    user_todo_summary: {open_count: 0, other_agent_scoped_open_count: 1},
    agent_todo_summary: agentSummary,
    agent_identity: identity,
  }).result;
  assert.equal(guarded, null);
});

test("agent_lane_frontier_hint covers claim, frontier actions, and monitor-only", () => {
  const identity = {agent_id: "peer-a", agent_model: "peer_v1"};

  const claimHint = evaluateAgentScopePolicy({
    action: "agent_lane_frontier_hint",
    goal_id: "goal-1",
    agent_identity: identity,
    agent_todo_summary: {},
    agent_lane_next_action: {todo_id: "todo_unowned1", selected_by: "unclaimed_todo"},
    agent_scope_frontier: null,
    lane_context: {is_due_monitor_attempt: false, requires_current_agent_attempt: false, lane: ""},
  }).result as Record<string, unknown>;
  assert.equal(claimHint.decision, "claim_unowned_in_scope");
  assert.equal(claimHint.target_todo_id, "todo_unowned1");

  const clearedHint = evaluateAgentScopePolicy({
    action: "agent_lane_frontier_hint",
    goal_id: "goal-1",
    agent_identity: identity,
    agent_todo_summary: {},
    agent_lane_next_action: null,
    agent_scope_frontier: {
      action: "successor_replan_required",
      cleared_without_successor_handoff_gates: [{todo_id: "todo_cleared1"}],
    },
    lane_context: {is_due_monitor_attempt: false, requires_current_agent_attempt: false, lane: ""},
  }).result as Record<string, unknown>;
  assert.equal(clearedHint.decision, "record_no_followup");
  assert.equal(clearedHint.reason_code, "cleared_handoff_without_successor");

  const exhaustedHint = evaluateAgentScopePolicy({
    action: "agent_lane_frontier_hint",
    goal_id: "goal-1",
    agent_identity: identity,
    agent_todo_summary: {},
    agent_lane_next_action: null,
    agent_scope_frontier: {action: "agent_scope_exhausted"},
    lane_context: {is_due_monitor_attempt: false, requires_current_agent_attempt: false, lane: ""},
  }).result as Record<string, unknown>;
  assert.equal(exhaustedHint.decision, "add_next_advancement");
  assert.equal(exhaustedHint.quiet_noop_allowed, true);

  const monitorOnly = evaluateAgentScopePolicy({
    action: "agent_lane_frontier_hint",
    goal_id: "goal-1",
    agent_identity: identity,
    agent_todo_summary: {
      current_agent_claimed_advancement_count: 0,
      current_agent_claimed_monitor_count: 1,
      executable_backlog_items: [],
    },
    agent_lane_next_action: null,
    agent_scope_frontier: null,
    lane_context: {
      is_due_monitor_attempt: false,
      requires_current_agent_attempt: false,
      lane: "continuous_monitor",
    },
  }).result as Record<string, unknown>;
  assert.equal(monitorOnly.decision, "quiet_noop_blocker");
  assert.equal(monitorOnly.reason_code, "only_current_agent_monitor_work_remains");
  assert.equal(monitorOnly.quiet_noop_allowed, true);
});

test("agent_scope_no_candidate_frontier produces all 4 frontier actions with precedence", () => {
  const identity = {agent_id: "peer-a", agent_model: "peer_v1"};
  const advancementLane = {
    is_due_monitor_attempt: false,
    requires_current_agent_attempt: false,
    lane: "advancement_task",
    has_advancement_contract: true,
    selected_todo_id: null,
    monitor_due_items: [],
  };

  // 1. agent_scope_exhausted
  const exhausted = evaluateAgentScopePolicy({
    action: "agent_scope_no_candidate_frontier",
    agent_identity: identity,
    agent_todo_summary: {
      current_agent_claimed_advancement_count: 0,
      unclaimed_priority_open_items: [],
    },
    agent_lane_next_action: null,
    lane_context: advancementLane,
    candidate_should_run: true,
  }).result as Record<string, unknown>;
  assert.equal(exhausted.action, "agent_scope_exhausted");
  assert.equal(exhausted.quiet_noop_allowed, true);

  // 2. reassignment_required (other-agent advancement items, sorted claimants)
  const reassignment = evaluateAgentScopePolicy({
    action: "agent_scope_no_candidate_frontier",
    agent_identity: identity,
    agent_todo_summary: {
      current_agent_claimed_advancement_count: 0,
      unclaimed_priority_open_items: [],
      claimed_advancement_open_items: [
        todo({todo_id: "todo_peer_z", index: 1, claimed_by: "peer-z"}),
        todo({todo_id: "todo_peer_b", index: 2, claimed_by: "peer-b"}),
      ],
      claim_scope: {other_agent_claimed_open_count: 2},
    },
    agent_lane_next_action: null,
    lane_context: advancementLane,
    candidate_should_run: true,
  }).result as Record<string, unknown>;
  assert.equal(reassignment.action, "reassignment_required");
  assert.deepEqual((reassignment.extra_fields as Record<string, unknown>).other_claimants, [
    "peer-b",
    "peer-z",
  ]);

  // 3. agent_scope_wait via blocking handoff gates
  const wait = evaluateAgentScopePolicy({
    action: "agent_scope_no_candidate_frontier",
    agent_identity: identity,
    agent_todo_summary: {
      current_agent_claimed_advancement_count: 0,
      unclaimed_priority_open_items: [],
      handoff_gates: [
        todo({
          todo_id: "todo_gate_1",
          gate_state: "blocking",
          claimed_by: "peer-c",
          excluded_agents: ["peer-a"],
        }),
      ],
    },
    agent_lane_next_action: null,
    lane_context: advancementLane,
    candidate_should_run: true,
  }).result as Record<string, unknown>;
  assert.equal(wait.action, "agent_scope_wait");
  assert.deepEqual((wait.extra_fields as Record<string, unknown>).blocking_handoff_claimants, [
    "peer-c",
  ]);

  // 4. successor_replan_required via cleared handoff (highest index wins, then todo_id)
  const cleared = evaluateAgentScopePolicy({
    action: "agent_scope_no_candidate_frontier",
    agent_identity: identity,
    agent_todo_summary: {
      current_agent_claimed_advancement_count: 0,
      unclaimed_priority_open_items: [],
      handoff_gates: [
        todo({
          todo_id: "todo_cleared_low",
          index: 2,
          gate_state: "cleared_without_successor",
          excluded_agents: ["peer-a"],
        }),
        todo({
          todo_id: "todo_cleared_high",
          index: 5,
          gate_state: "cleared_without_successor",
          excluded_agents: ["peer-a"],
          unblocks_todo_id: "todo_target_1",
        }),
      ],
    },
    agent_lane_next_action: null,
    lane_context: advancementLane,
    candidate_should_run: true,
  }).result as Record<string, unknown>;
  assert.equal(cleared.action, "successor_replan_required");
  assert.equal(cleared.requires_replan, true);
  assert.match(String(cleared.reason), /todo_cleared_high for unblocked todo todo_target_1/);
});

test("candidate and handoff-gate selector actions share single TS owner semantics", async () => {
  const summary = {
    deferred_resume_candidates: [
      todo({
        todo_id: "todo_def_ready",
        index: 2,
        status: "deferred",
        claimed_by: "peer-a",
        resume_ready: true,
        text: "  [P0] Ready deferred item  ",
      }),
      todo({
        todo_id: "todo_def_ready",
        index: 2,
        status: "deferred",
        claimed_by: "peer-a",
        resume_ready: true,
        text: "  [P0] Ready deferred item  ",
      }),
      todo({
        todo_id: "todo_def_excluded",
        index: 1,
        status: "deferred",
        excluded_agents: ["peer-a"],
        resume_ready: true,
        text: "[P0] Excluded deferred item",
      }),
      todo({
        todo_id: "todo_def_not_ready",
        index: 3,
        status: "deferred",
        claimed_by: "peer-a",
        resume_ready: false,
        text: "[P0] Not ready yet",
      }),
    ],
    current_agent_monitor_blocked_resume_candidates: [
      todo({
        todo_id: "todo_mon_blocked",
        index: 1,
        status: "deferred",
        resume_ready: false,
        blocking_monitor_todo_id: "todo_mon_1",
        text: "Blocked by monitor",
      }),
    ],
    handoff_gates: [
      todo({
        todo_id: "todo_gate_1",
        index: 1,
        gate_state: "blocking",
        excluded_agents: ["peer-a"],
        claimed_by: "peer-b",
        text: "  Peer B gate  ",
      }),
      todo({
        todo_id: "todo_gate_cleared",
        index: 2,
        gate_state: "cleared_without_successor",
        excluded_agents: ["peer-a"],
        text: "Cleared gate",
      }),
    ],
    route_continuation_replan_candidates: [
      todo({
        todo_id: "todo_route_1",
        index: 1,
        route_id: "route-a",
        route_continuation_reason: "stale_handoff",
        text: "Continue route A",
      }),
      todo({
        todo_id: "todo_route_ignored",
        index: 2,
        route_continuation_replan_required: false,
        text: "Not required",
      }),
    ],
  };

  const deferred = (await dispatchEffectRuntimeMethod(handlers, "agents.scope.evaluate", {
    action: "deferred_resume_candidates",
    agent_todo_summary: summary,
    agent_id: "peer-a",
  })) as {result: Record<string, unknown>[]};
  assert.deepEqual(
    deferred.result.map((row) => row.todo_id),
    ["todo_def_ready"],
  );
  assert.equal(deferred.result[0]!.text, "[P0] Ready deferred item");

  const monitorBlocked = evaluateAgentScopePolicy({
    action: "monitor_blocked_resume_candidates",
    agent_todo_summary: summary,
    agent_id: "peer-a",
  }).result as Record<string, unknown>[];
  assert.deepEqual(
    monitorBlocked.map((row) => row.todo_id),
    ["todo_mon_blocked"],
  );
  assert.equal(monitorBlocked[0]!.blocking_monitor_todo_id, "todo_mon_1");
  assert.deepEqual(
    evaluateAgentScopePolicy({
      action: "monitor_blocked_resume_candidates",
      agent_todo_summary: null,
      agent_id: "peer-a",
    }).result,
    [],
  );

  const blockingGates = evaluateAgentScopePolicy({
    action: "blocking_handoff_gates",
    agent_todo_summary: summary,
    agent_id: "peer-a",
  }).result as Record<string, unknown>[];
  assert.deepEqual(
    blockingGates.map((row) => row.todo_id),
    ["todo_gate_1"],
  );
  assert.equal(blockingGates[0]!.text, "Peer B gate");
  assert.deepEqual(
    evaluateAgentScopePolicy({
      action: "blocking_handoff_gates",
      agent_todo_summary: summary,
      agent_id: null,
    }).result,
    [],
  );

  const routeCandidates = evaluateAgentScopePolicy({
    action: "route_continuation_replan_candidates",
    agent_todo_summary: summary,
    agent_id: "peer-a",
  }).result as Record<string, unknown>[];
  assert.deepEqual(
    routeCandidates.map((row) => row.todo_id),
    ["todo_route_1"],
  );
  assert.equal(routeCandidates[0]!.route_continuation_replan_required, true);
  assert.equal(routeCandidates[0]!.route_id, "route-a");
});

test("only a reviewed hold lets an owned same-priority successor pass ordinary nomination", () => {
  const ready = todo({todo_id: "due", status: "deferred", priority: "P1", claimed_by: "peer-a", resume_ready: true});
  const request = {
    action: "agent_scope_no_candidate_frontier",
    agent_identity: {agent_id: "peer-a", agent_model: "peer_v1"},
    agent_lane_next_action: todo({priority: "P1", claimed_by: "peer-a"}),
    candidate_should_run: true,
    lane_context: {lane: "advancement_task", is_due_monitor_attempt: false, monitor_due_items: [],
      requires_current_agent_attempt: true, has_advancement_contract: true, selected_todo_id: "todo_default"},
    held_frontier_reviewed: true,
  };
  const check = (change = {}, item = {}) => evaluateAgentScopePolicy({
    ...request, ...change, agent_todo_summary: {deferred_resume_candidates: [{...ready, ...item}]},
  }).result;
  assert.equal((check() as Record<string, unknown>).action, "successor_replan_required");
  assert.equal(check({held_frontier_reviewed: false}), null);
  assert.equal(check({candidate_should_run: false}), null);
  assert.equal(check({agent_lane_next_action: {...request.agent_lane_next_action, selected_by: "agent_action_selection"}}), null);
  for (const change of [{resume_ready: false}, {claimed_by: null}, {claimed_by: "peer-b"},
    {excluded_agents: ["peer-a"]}, {priority: "P2"}]) assert.equal(check({}, change), null);
});
