import assert from "node:assert/strict";
import test from "node:test";

import {
  createEffectRuntimeHandlers,
  dispatchEffectRuntimeMethod,
} from "../../loopx/control_plane/effect_runtime_handlers.ts";
import { projectReplanSemantics } from "../../loopx/control_plane/work_items/replan_semantics.ts";
import { EffectRuntimeRequestError } from "../../loopx/control_plane/effect_runtime_errors.ts";
import {
  GOAL_FRONTIER_REPLAN_RULE_DECISION_SCHEMA_VERSION,
  GOAL_FRONTIER_REPLAN_RULE_ORDER,
  GOAL_FRONTIER_REPLAN_RULE_POLICY_REQUEST_SCHEMA,
  GOAL_FRONTIER_REPLAN_RULE_POLICY_RESULT_SCHEMA,
  buildRuleReplanObligation,
  evaluateGoalFrontierReplanRules,
  selectGoalFrontierReplanRule,
} from "../../loopx/control_plane/goals/goal_frontier/replan_rules_policy.ts";

test("selectGoalFrontierReplanRule enforces exact 17-rule precedence and wire rule_index order", () => {
  const intake = {idle_delegation: true, acceptance_gap_count: 1, selectable_frontier_advancement: 1,
    ready_deferred_successor_count: 1};
  const cases: Array<[Record<string, unknown>, string, boolean]> = [
    [intake, "vision_acceptance_gap", true],
    [{...intake, idle_delegation: false}, "ready_deferred_successor", false],
    [{...intake, acceptance_gap_count: 0}, "ready_deferred_successor", false],
    [{...intake, vision_gap_acknowledged: true}, "ready_deferred_successor", false],
    [{...intake, blocking_handoff_gate_count: 1}, "blocking_handoff_gate", false],
    [{...intake, existing_replan_required: true}, "existing_obligation", false],
    [{...intake, blocking_user_open_count: 1}, "open_user_todo", false],
    [{ existing_replan_required: true, blocking_handoff_gate_count: 1 }, "existing_obligation", false],
    [{ blocking_handoff_gate_count: 1, acceptance_gap_count: 1 }, "blocking_handoff_gate", false],
    [{ ready_deferred_successor_count: 1 }, "ready_deferred_successor", false],
    [{ blocking_user_open_count: 1, acceptance_gap_count: 1 }, "open_user_todo", false],
    [{ succession_gap_count: 1, acceptance_gap_count: 1 }, "todo_succession_gap", true],
    [{ acceptance_gap_count: 1 }, "vision_acceptance_gap", true],
    [
      {
        acceptance_gap_count: 1,
        selectable_frontier_advancement: 1,
        outcome_checkpoint_replan_required: true,
      },
      "vision_acceptance_gap",
      true,
    ],
    [{ long_todo_chain_triggered: true, selectable_frontier_advancement: 15 }, "long_todo_chain", true],
    [
      {
        current_agent_blocker_count: 1,
        capability_gap_pending: true,
        monitor_no_change_streak_triggered: true,
        monitor_only_lane: true,
        monitor_count: 1,
      },
      "current_agent_blocker",
      false,
    ],
    [{ capability_gap_pending: true }, "capability_evidence_gap", true],
    [
      {
        monitor_no_change_streak_triggered: true,
        monitor_only_lane: true,
        monitor_count: 1,
        user_open_count: 1,
      },
      "monitor_no_change_streak",
      true,
    ],
    [{ user_open_count: 1, monitor_only_lane: true }, "user_action_owns_empty_frontier", false],
    [{}, "not_monitor_only", false],
    [{ monitor_only_lane: true }, "no_open_monitor", false],
    [
      { monitor_only_lane: true, monitor_count: 1, agent_advancement_count: 1 },
      "advancement_remains",
      false,
    ],
    [{ monitor_only_lane: true, monitor_count: 1, monitor_due_count: 1 }, "due_monitor_execution", false],
    [
      { monitor_only_lane: true, monitor_count: 1, future_monitor_schedule_present: true },
      "future_monitor_wait",
      false,
    ],
    [{ monitor_only_lane: true, monitor_count: 1 }, "monitor_frontier_exhausted", true],
  ];

  for (const [facts, expectedRule, expectedDerives] of cases) {
    const decision = selectGoalFrontierReplanRule(facts);
    assert.equal(decision.schema_version, GOAL_FRONTIER_REPLAN_RULE_DECISION_SCHEMA_VERSION);
    assert.equal(decision.rule, expectedRule);
    assert.equal(decision.rule_index, GOAL_FRONTIER_REPLAN_RULE_ORDER.indexOf(expectedRule));
    assert.equal(decision.derives_obligation, expectedDerives);
  }
  assert.equal(GOAL_FRONTIER_REPLAN_RULE_ORDER.indexOf("capability_evidence_gap"), 16);
  assert.equal(GOAL_FRONTIER_REPLAN_RULE_ORDER.indexOf("user_action_owns_empty_frontier"), 4);
});

test("only a committed intake checkpoint covers the held snapshot, independently of vision coverage", () => {
  const held = {obligation_id: "replan-0123456789abcdef", frontier_revision: "a".repeat(64) + ":1"};
  const checkpoint = {kind: "unlinked_incoming_delegation", frontier_revision: held.frontier_revision};
  const outcomes = ["fresh_vision_path_outcome"];
  const delta = {obligation_id: held.obligation_id, accepted: true, outcomes,
    satisfying_outcomes: outcomes, trigger_checkpoints: [checkpoint]};
  const read = (changes = {}, recorded = true) => projectReplanSemantics({
    operation: "vision_ack", acceptance_gaps: [], held_intake: held,
    ack: {generated_at: "2025-01-01T00:00:00Z", recorded, semantic_delta: {...delta, ...changes}},
  });
  assert.equal(read().held_intake_reviewed, true);
  assert.equal(read().acknowledged, false);
  assert.equal(read({}, false).held_intake_reviewed, undefined);
  for (const change of [{accepted: false}, {satisfying_outcomes: []}, {obligation_id: "replan-1123456789abcdef"},
    {trigger_checkpoints: []}, {trigger_checkpoints: [{...checkpoint, frontier_revision: "a".repeat(64) + ":2"}]}]) {
    assert.equal(read(change).held_intake_reviewed, undefined);
  }
});

test("buildRuleReplanObligation builds all 6 deriving rules with in-process novelty policy and identity", () => {
  // 1. capability_evidence_gap pass-through
  const cap = { required: true, kind: "capability_gap" };
  assert.deepEqual(
    buildRuleReplanObligation({ rule: "capability_evidence_gap", capability_obligation: cap }),
    cap,
  );
  assert.equal(
    buildRuleReplanObligation({ rule: "capability_evidence_gap", capability_obligation: null }),
    null,
  );

  // 2. todo_succession_gap (bounded to 3 triggers, lifecycle settlement resolution_mode)
  const succession = buildRuleReplanObligation({
    rule: "todo_succession_gap",
    agent_id: "agent-a",
    succession_gap_items: [
      { todo_id: "todo_001", text: "first", claimed_by: "agent-a", completion_turn_key: "t1" },
      { todo_id: "todo_002", title: "second title" },
      { todo_id: "todo_003" },
      { todo_id: "todo_004", text: "fourth omitted from triggers" },
    ],
  });
  assert.ok(succession);
  assert.equal(succession.resolution_mode, "todo_lifecycle_settlement");
  assert.equal(succession.trigger_count, 4);
  assert.equal((succession.triggers as unknown[]).length, 3);
  assert.equal((succession.triggers as Array<Record<string, unknown>>)[1].text, "second title");
  assert.equal(
    (succession.triggers as Array<Record<string, unknown>>)[2].text,
    "completed advancement needs a successor or no-followup rationale",
  );
  assert.match(String(succession.obligation_id), /^replan-[a-f0-9]{16}$/);
  assert.equal(
    (succession.replan_novelty_policy as Record<string, unknown>).writeback,
    "todo_lifecycle_or_typed_successor",
  );

  // 3. vision_acceptance_gap with held trigger, preserved delegation checkpoint, omitted counts, and prior rearm fallback
  const vision = buildRuleReplanObligation({
    rule: "vision_acceptance_gap",
    agent_id: "agent-a",
    compact_acceptance_gaps: [
      {
        kind: "goal_acceptance_stale",
        agent_id: "agent-a",
        frontier_revision: "rev-1",
        legacy_frontier_revision: "legacy-1",
        resolution_hint: "Hint 1.",
      },
      { kind: "vision_acceptance_gap", agent_id: "agent-a", resolution_hint: "Hint 2." },
      { kind: "vision_acceptance_gap", agent_id: "agent-a", resolution_hint: "Hint 3." },
      { kind: "vision_acceptance_gap", agent_id: "agent-a", resolution_hint: "Hint 4." },
      {
        kind: "unlinked_incoming_delegation",
        agent_id: "agent-a",
        frontier_revision: "req-1:2",
        resolution_hint: "Hint 5.",
      },
    ],
    latest_replan_ack: {},
    prior_rearm_ack: { semantic_delta: { obligation_id: "replan-0123456789abcdef" } },
  });
  assert.ok(vision);
  assert.deepEqual(vision.todo_actions, []);
  assert.equal((vision.triggers as unknown[]).length, 4);
  assert.deepEqual(vision.omitted_trigger_kind_counts, { vision_acceptance_gap: 1 });
  assert.equal(vision.rearmed_after_obligation_id, "replan-0123456789abcdef");
  assert.match(String(vision.legacy_obligation_id), /^replan-[a-f0-9]{16}$/);
  assert.ok(String(vision.recommended_action).startsWith("Hint 1. Hint 2. Hint 3. Hint 4. Hint 5."));

  // 4. long_todo_chain
  const longChain = buildRuleReplanObligation({
    rule: "long_todo_chain",
    agent_id: "agent-a",
    long_chain_observation: {
      trigger: { frontier_revision: "chain-rev-1", threshold: 18, trigger_count: 19 },
      threshold: 15,
      trigger_count: 15,
    },
    long_chain_ack_decision: { rearmed_after_obligation_id: "replan-fedcba9876543210" },
  });
  assert.ok(longChain);
  assert.equal(longChain.stall_threshold, 18);
  assert.equal(longChain.trigger_count, 19);
  assert.equal(longChain.rearmed_after_obligation_id, "replan-fedcba9876543210");

  // 5. monitor_no_change_streak
  const streak = buildRuleReplanObligation({
    rule: "monitor_no_change_streak",
    agent_id: "agent-a",
    monitor_no_change_trigger: { kind: "monitor_no_change_streak", monitor_target_id: "todo_m1" },
  });
  assert.ok(streak);
  assert.equal(streak.stall_threshold, 5);
  assert.equal(streak.agent_id, "agent-a");

  // 6. monitor_frontier_exhausted (no top-level agent_id; trigger retains agent_id & counts)
  const exhausted = buildRuleReplanObligation({
    rule: "monitor_frontier_exhausted",
    agent_id: "agent-a",
    agent_counts: { open: 2, monitor: 1 },
    future_schedule_present: true,
  });
  assert.ok(exhausted);
  assert.equal("agent_id" in exhausted, false);
  const exhaustedTrigger = (exhausted.triggers as Array<Record<string, unknown>>)[0];
  assert.equal(exhaustedTrigger.agent_id, "agent-a");
  assert.equal(exhaustedTrigger.agent_open_count, 2);
  assert.equal(exhaustedTrigger.agent_monitor_open_count, 1);
  assert.equal(exhaustedTrigger.future_monitor_schedule_present, true);
});

test("evaluateGoalFrontierReplanRules supports fused evaluate, fails closed on bad inputs, and is registered", async () => {
  const handlers = createEffectRuntimeHandlers({
    fingerprint: "test-fingerprint",
    requestShutdown: () => undefined,
  });
  assert.ok(handlers.has("goal.replan_rules.evaluate"), "goal.replan_rules.evaluate must be registered");

  const nonDeriving = (await dispatchEffectRuntimeMethod(handlers, "goal.replan_rules.evaluate", {
    schema_version: GOAL_FRONTIER_REPLAN_RULE_POLICY_REQUEST_SCHEMA,
    operation: "evaluate",
    facts: { monitor_only_lane: false },
  })) as Record<string, unknown>;
  assert.equal(nonDeriving.schema_version, GOAL_FRONTIER_REPLAN_RULE_POLICY_RESULT_SCHEMA);
  assert.equal((nonDeriving.decision as Record<string, unknown>).rule, "not_monitor_only");
  assert.equal(nonDeriving.obligation, null);

  const deriving = (await dispatchEffectRuntimeMethod(handlers, "goal.replan_rules.evaluate", {
    schema_version: GOAL_FRONTIER_REPLAN_RULE_POLICY_REQUEST_SCHEMA,
    operation: "evaluate",
    facts: { monitor_only_lane: true, monitor_count: 1 },
    agent_id: "agent-z",
    agent_counts: { open: 1, monitor: 1 },
    future_schedule_present: false,
  })) as Record<string, unknown>;
  assert.equal((deriving.decision as Record<string, unknown>).rule, "monitor_frontier_exhausted");
  assert.ok(deriving.obligation);

  assert.throws(
    () =>
      evaluateGoalFrontierReplanRules({
        schema_version: "wrong_v99",
        operation: "select",
        facts: {},
      }),
    EffectRuntimeRequestError,
  );
  assert.throws(
    () =>
      evaluateGoalFrontierReplanRules({
        schema_version: GOAL_FRONTIER_REPLAN_RULE_POLICY_REQUEST_SCHEMA,
        operation: "unknown_op",
      }),
    EffectRuntimeRequestError,
  );
  assert.throws(
    () =>
      buildRuleReplanObligation({
        rule: "not_monitor_only",
      }),
    EffectRuntimeRequestError,
  );
  assert.throws(
    () =>
      buildRuleReplanObligation({
        rule: "monitor_no_change_streak",
        monitor_no_change_trigger: null,
      }),
    EffectRuntimeRequestError,
  );
});

test("receipt matching uses each predecessor's chain checkpoint and keeps live gates", () => {
  const revision = "a".repeat(64);
  const id = "replan-bbbbbbbbbbbbbbbb";
  const observation = {trigger: {threshold: 15, trigger_count: 16, frontier_revision: revision},
    threshold: 15, trigger_count: 16, frontier_revision_complete: true, frontier_revision: revision};
  const ack = (frontier_revision: string) => ({recorded: true, semantic_delta: {accepted: true,
    obligation_id: id, trigger_kinds: ["long_todo_chain"],
    trigger_checkpoints: [{kind: "long_todo_chain", frontier_revision}]}});
  const expected = buildRuleReplanObligation({rule: "long_todo_chain", agent_id: "agent-a",
    long_chain_observation: observation, long_chain_ack_decision: {rearmed_after_obligation_id: id}});
  assert.ok(expected);
  const match = (sources: unknown[], gates = {}) => evaluateGoalFrontierReplanRules({
    schema_version: GOAL_FRONTIER_REPLAN_RULE_POLICY_REQUEST_SCHEMA, operation: "match_receipt",
    agent_id: "agent-a", obligation_id: expected.obligation_id, source_acks: sources,
    facts: {selectable_frontier_advancement: 0, ...gates}, long_chain_observation: observation,
  }).obligation;
  const changed = ack("c".repeat(64));
  assert.equal(match([ack(revision), null]), null);
  assert.deepEqual(match([null, changed]), expected);
  assert.equal(match([changed], {blocking_handoff_gate_count: 1}), null);
});
