import assert from "node:assert/strict";
import test from "node:test";

import {AgentScopeFrontierAction} from "../../loopx/control_plane/agents/agent_scope_frontier.generated.ts";
import {EffectiveAction} from "../../loopx/control_plane/quota/effective_action.generated.ts";
import {
  AUTOMATION_LIVENESS_REQUEST_SCHEMA,
  AUTOMATION_LIVENESS_RESULT_SCHEMA,
  buildAutomationLiveness,
  evaluateAutomationLivenessPolicy,
} from "../../loopx/control_plane/scheduler/automation_liveness_policy.ts";

test("recommended_mode stop branches disable keep_active and allow pause", () => {
  const goalStopped = buildAutomationLiveness({
    heartbeat_recommendation: {recommended_mode: "goal_stopped"},
  });
  assert.equal(goalStopped.schema_version, "automation_liveness_v0");
  assert.equal(goalStopped.keep_active, false);
  assert.equal(goalStopped.pause_allowed, true);
  assert.equal(goalStopped.automation_action, "stop_goal_stopped");
  assert.equal(goalStopped.next_trigger, "explicit Goal lifecycle resume");

  const quotaPaused = buildAutomationLiveness({
    heartbeat_recommendation: {recommended_mode: "quota_paused"},
  });
  assert.equal(quotaPaused.keep_active, false);
  assert.equal(quotaPaused.pause_allowed, true);
  assert.equal(quotaPaused.automation_action, "stop_quota_paused");

  const interrupted = buildAutomationLiveness({
    heartbeat_recommendation: {recommended_mode: "host_turn_interrupted"},
  });
  assert.equal(interrupted.keep_active, false);
  assert.equal(interrupted.pause_allowed, true);
  assert.equal(interrupted.automation_action, "stop_host_turn_interrupted");
});

test("effective_action branches cover monitor-only, terminal, peer backoff, quiet, settled, and upgrade", () => {
  const monitorOnly = buildAutomationLiveness({
    effective_action: EffectiveAction.AGENT_MONITOR_ONLY,
  });
  assert.equal(monitorOnly.keep_active, true);
  assert.equal(monitorOnly.pause_allowed, false);
  assert.equal(monitorOnly.automation_action, "keep_active_monitor_only");

  const terminal = buildAutomationLiveness({
    effective_action: EffectiveAction.TERMINAL_NO_FOLLOWUP,
  });
  assert.equal(terminal.keep_active, false);
  assert.equal(terminal.pause_allowed, true);
  assert.equal(terminal.automation_action, "stop_terminal_no_followup");

  const peerBlocked = buildAutomationLiveness({
    effective_action: EffectiveAction.PEER_COORDINATION_BLOCKED,
  });
  assert.equal(peerBlocked.keep_active, true);
  assert.equal(
    peerBlocked.automation_action,
    "keep_active_peer_coordination_backoff",
  );

  const monitorQuietByAction = buildAutomationLiveness({
    effective_action: EffectiveAction.MONITOR_QUIET_SKIP,
  });
  assert.equal(monitorQuietByAction.automation_action, "keep_active_quiet");
  assert.match(
    String(monitorQuietByAction.next_trigger),
    /autonomous_replan_required$/,
  );

  const monitorQuietByMode = buildAutomationLiveness({
    heartbeat_recommendation: {
      recommended_mode: "monitor_quiet_until_material_transition",
    },
  });
  assert.deepEqual(monitorQuietByMode, monitorQuietByAction);

  const settled = buildAutomationLiveness({
    effective_action: EffectiveAction.HEARTBEAT_SETTLED_SKIP,
  });
  assert.equal(settled.automation_action, "keep_active_quiet");
  assert.equal(
    settled.next_trigger,
    "next heartbeat turn with a fresh turn identity",
  );

  const upgrade = buildAutomationLiveness({
    effective_action: EffectiveAction.AUTOMATION_PROMPT_UPGRADE_REQUIRED,
  });
  assert.equal(upgrade.automation_action, "repair_automation_prompt_identity");
  assert.equal("next_trigger" in upgrade, false);
});

test("agent-scope frontier branches distinguish successor replan with/without monitor gate and other actions", () => {
  const gateRepair = buildAutomationLiveness({
    effective_action: AgentScopeFrontierAction.SUCCESSOR_REPLAN_REQUIRED,
    agent_scope_frontier: {
      monitor_blocked_resume_candidates: ["todo-1"],
    },
  });
  assert.equal(gateRepair.automation_action, "execute_bounded_work");
  assert.match(String(gateRepair.reason), /standing monitor/);

  const deferredSuccessor = buildAutomationLiveness({
    effective_action: AgentScopeFrontierAction.SUCCESSOR_REPLAN_REQUIRED,
    agent_scope_frontier: {
      monitor_blocked_resume_candidates: [],
    },
  });
  assert.equal(deferredSuccessor.automation_action, "execute_bounded_work");
  assert.match(String(deferredSuccessor.reason), /ready deferred successor/);

  const exhausted = buildAutomationLiveness({
    effective_action: AgentScopeFrontierAction.AGENT_SCOPE_EXHAUSTED,
  });
  assert.equal(exhausted.automation_action, "keep_active_quiet");
  assert.match(String(exhausted.reason), /no in-scope runnable candidate/);

  const wait = buildAutomationLiveness({
    effective_action: AgentScopeFrontierAction.AGENT_SCOPE_WAIT,
  });
  assert.deepEqual(wait, exhausted);

  const reassign = buildAutomationLiveness({
    effective_action: AgentScopeFrontierAction.REASSIGNMENT_REQUIRED,
  });
  assert.deepEqual(reassign, exhausted);
});

test("execution obligation, autonomous replan mode, mapped noop, and default fallback", () => {
  const obligation = buildAutomationLiveness({
    execution_obligation: {must_attempt_work: true},
  });
  assert.equal(obligation.automation_action, "execute_bounded_work");
  assert.equal("next_trigger" in obligation, false);

  const autonomousReplan = buildAutomationLiveness({
    heartbeat_recommendation: {
      recommended_mode: EffectiveAction.AUTONOMOUS_REPLAN_REQUIRED,
    },
  });
  assert.deepEqual(autonomousReplan, obligation);

  const mappedNoop = buildAutomationLiveness({
    heartbeat_recommendation: {recommended_mode: "mapped_noop_if_unchanged"},
  });
  assert.equal(mappedNoop.automation_action, "keep_active_noop_if_unchanged");
  assert.equal("next_trigger" in mappedNoop, false);

  const fallback = buildAutomationLiveness({});
  assert.equal(fallback.automation_action, "keep_active");
  assert.equal(fallback.keep_active, true);
  assert.equal(fallback.pause_allowed, false);
  assert.equal("next_trigger" in fallback, false);
});

test("handler validates request schema and object payload fail-closed", () => {
  const result = evaluateAutomationLivenessPolicy({
    schema_version: AUTOMATION_LIVENESS_REQUEST_SCHEMA,
    payload: {effective_action: EffectiveAction.NORMAL_RUN},
  });
  assert.equal(result.schema_version, AUTOMATION_LIVENESS_RESULT_SCHEMA);
  assert.equal(
    (result.liveness as {automation_action: string}).automation_action,
    "keep_active",
  );

  assert.throws(
    () =>
      evaluateAutomationLivenessPolicy({
        schema_version: "wrong_v0",
        payload: {},
      }),
    /schema_version/,
  );
  assert.throws(
    () =>
      evaluateAutomationLivenessPolicy({
        schema_version: AUTOMATION_LIVENESS_REQUEST_SCHEMA,
        payload: "not-an-object" as unknown as Record<string, never>,
      }),
    /requires object payload/,
  );
});
