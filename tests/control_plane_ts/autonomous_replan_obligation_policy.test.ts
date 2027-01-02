import assert from "node:assert/strict";
import test from "node:test";

import {EffectRuntimeRequestError} from "../../loopx/control_plane/effect_runtime_errors.ts";
import {
  AUTONOMOUS_REPLAN_OBLIGATION_REQUEST_SCHEMA,
  AUTONOMOUS_REPLAN_OBLIGATION_RESULT_SCHEMA,
  evaluateAutonomousReplanObligationPolicy,
} from "../../loopx/control_plane/work_items/autonomous_replan_obligation_policy.ts";

test("build_obligation composes dead_monitor detector, guidance, novelty policy, and threshold", () => {
  const response = evaluateAutonomousReplanObligationPolicy({
    schema_version: AUTONOMOUS_REPLAN_OBLIGATION_REQUEST_SCHEMA,
    operation: "build_obligation",
    evidence: [
      {
        kind: "dead_monitor_repeat",
        monitor_target_id: "mon-42",
        run_count: 5,
        threshold: "6",
      },
    ],
    first_open_text: "Watch monitor lane",
    first_open_priority: "P1",
    first_open_claimed_by: "\u00a0agent-alpha\u00a0",
    autonomous_replan_schema_version: "autonomous_replan_obligation_v0",
    autonomous_replan_stall_threshold: 2,
    dead_monitor_repeat_threshold: 5,
    dead_monitor_repeat_schema_version: "dead_monitor_repeat_v0",
    stop_condition: "stop on boundary",
  });

  assert.equal(response.schema_version, AUTONOMOUS_REPLAN_OBLIGATION_RESULT_SCHEMA);
  const obligation = response.obligation as Record<string, unknown>;
  assert.equal(obligation.required, true);
  assert.equal(obligation.stall_threshold, 6);
  assert.equal(obligation.agent_id, "agent-alpha");
  assert.deepEqual(obligation.guidance_actions, [
    "set_watch_expiry",
    "write_blocker",
    "supersede_monitor",
    "create_successor",
  ]);
  assert.deepEqual(obligation.dead_monitor_detector, {
    schema_version: "dead_monitor_repeat_v0",
    monitor_target_id: "mon-42",
    run_count: 5,
    threshold: "6",
    required_resolution: [
      "watch_lane_expiry",
      "blocker",
      "todo_supersede",
      "successor_runnable_todo",
    ],
  });
  assert.equal(typeof obligation.obligation_id, "string");
  assert.ok((obligation.obligation_id as string).length > 0);
  assert.match(
    String(obligation.recommended_action),
    /host-projected coverage ledger/,
  );
});

test("build_obligation handles blocked_successor and single-vs-multi agent attribution", () => {
  const blocked = evaluateAutonomousReplanObligationPolicy({
    schema_version: AUTONOMOUS_REPLAN_OBLIGATION_REQUEST_SCHEMA,
    operation: "build_obligation",
    evidence: [
      {
        kind: "blocked_successor_no_progress_repeat",
        agent_id: "worker-1",
        todo_id: "T-1",
      },
    ],
    first_open_text: null,
    first_open_priority: null,
    first_open_claimed_by: "fallback-agent",
    autonomous_replan_schema_version: "autonomous_replan_obligation_v0",
    autonomous_replan_stall_threshold: 2,
    dead_monitor_repeat_threshold: 5,
    dead_monitor_repeat_schema_version: "dead_monitor_repeat_v0",
    stop_condition: "stop on boundary",
  }).obligation as Record<string, unknown>;

  assert.equal(blocked.agent_id, "worker-1");
  assert.equal(blocked.stall_threshold, 2);
  assert.deepEqual(blocked.guidance_actions, [
    "discover_safe_successor",
    "create_successor",
    "write_blocker",
    "record_coverage_terminal",
  ]);
  assert.equal(blocked.dead_monitor_detector, undefined);

  const multiAgent = evaluateAutonomousReplanObligationPolicy({
    schema_version: AUTONOMOUS_REPLAN_OBLIGATION_REQUEST_SCHEMA,
    operation: "build_obligation",
    evidence: [
      {kind: "stall_loop", agent_id: "worker-1"},
      {kind: "stall_loop", agent_id: "worker-2"},
    ],
    first_open_text: null,
    first_open_priority: null,
    first_open_claimed_by: "fallback-agent",
    autonomous_replan_schema_version: "autonomous_replan_obligation_v0",
    autonomous_replan_stall_threshold: 3,
    dead_monitor_repeat_threshold: 5,
    dead_monitor_repeat_schema_version: "dead_monitor_repeat_v0",
    stop_condition: "stop on boundary",
  }).obligation as Record<string, unknown>;

  assert.equal(Object.hasOwn(multiAgent, "agent_id"), false);
  assert.deepEqual(multiAgent.guidance_actions, [
    "keep",
    "split",
    "add",
    "retire",
    "ask_decision",
  ]);
});

test("build_payload preserves include_agent_id, extra_fields, rearmed_after_obligation_id, and rejects non-bool", () => {
  const result = evaluateAutonomousReplanObligationPolicy({
    schema_version: AUTONOMOUS_REPLAN_OBLIGATION_REQUEST_SCHEMA,
    operation: "build_payload",
    schema_version_value: "autonomous_replan_obligation_v0",
    stall_threshold: 1,
    trigger_count: 1,
    triggers: [{kind: "periodic_review_due"}],
    guidance_actions: ["keep"],
    todo_actions: [],
    stop_condition: "stop safely",
    recommended_action: "review frontier",
    agent_id: null,
    include_agent_id: true,
    rearmed_after_obligation_id: "replan-0123456789abcdef",
    extra_fields: {frontier_identity: "frontier:demo"},
  }).obligation as Record<string, unknown>;

  assert.equal(Object.hasOwn(result, "agent_id"), true);
  assert.equal(result.agent_id, null);
  assert.equal(result.frontier_identity, "frontier:demo");
  assert.equal(result.rearmed_after_obligation_id, "replan-0123456789abcdef");

  assert.throws(
    () =>
      evaluateAutonomousReplanObligationPolicy({
        schema_version: AUTONOMOUS_REPLAN_OBLIGATION_REQUEST_SCHEMA,
        operation: "build_payload",
        schema_version_value: "autonomous_replan_obligation_v0",
        stall_threshold: 1,
        trigger_count: 1,
        triggers: [],
        guidance_actions: [],
        todo_actions: [],
        stop_condition: "stop safely",
        recommended_action: "review frontier",
        agent_id: null,
        include_agent_id: "false" as unknown as boolean,
        rearmed_after_obligation_id: null,
        extra_fields: null,
      }),
    EffectRuntimeRequestError,
  );
});

test("monitor_wait_acknowledged skips neutral and quota_monitor_poll rows and stops on substantive rows", () => {
  const acked = evaluateAutonomousReplanObligationPolicy({
    schema_version: AUTONOMOUS_REPLAN_OBLIGATION_REQUEST_SCHEMA,
    operation: "monitor_wait_acknowledged",
    rows: [
      {ack_recorded: false, classification: "\u00a0"},
      {ack_recorded: false, classification: "quota_monitor_poll"},
      {ack_recorded: false, classification: "neutral_check"},
      {ack_recorded: true, classification: "progress"},
    ],
    neutral_classifications: ["neutral_check"],
  });
  assert.equal(acked.acknowledged, true);

  const blockedByProgress = evaluateAutonomousReplanObligationPolicy({
    schema_version: AUTONOMOUS_REPLAN_OBLIGATION_REQUEST_SCHEMA,
    operation: "monitor_wait_acknowledged",
    rows: [
      {ack_recorded: false, classification: "progress"},
      {ack_recorded: true, classification: "replan"},
    ],
    neutral_classifications: ["neutral_check"],
  });
  assert.equal(blockedByProgress.acknowledged, false);
});

test("select_external_review_indices scopes to explicit or newest non-neutral attributable agent", () => {
  const inferred = evaluateAutonomousReplanObligationPolicy({
    schema_version: AUTONOMOUS_REPLAN_OBLIGATION_REQUEST_SCHEMA,
    operation: "select_external_review_indices",
    rows: [
      {index: 0, classification: "neutral_check", owner: "agent-old"},
      {index: 1, classification: "progress", owner: "agent-a"},
      {index: 2, classification: "progress", owner: "agent-b"},
      {index: 3, classification: "progress", owner: null},
    ],
    neutral_classifications: ["neutral_check"],
    agent_id: null,
  });
  assert.deepEqual(inferred.indices, [1, 3]);

  const explicit = evaluateAutonomousReplanObligationPolicy({
    schema_version: AUTONOMOUS_REPLAN_OBLIGATION_REQUEST_SCHEMA,
    operation: "select_external_review_indices",
    rows: [
      {index: 0, classification: "progress", owner: "agent-a"},
      {index: 1, classification: "progress", owner: "agent-b"},
    ],
    neutral_classifications: [],
    agent_id: "\u00a0agent-b\u00a0",
  });
  assert.deepEqual(explicit.indices, [1]);
});
