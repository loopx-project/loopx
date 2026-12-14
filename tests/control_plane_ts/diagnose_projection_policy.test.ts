import test from "node:test";
import assert from "node:assert/strict";

import {
  compactInteractionContract,
  compactQuotaSignals,
  compactSchedulerHint,
  compactTextSignals,
  evaluateDiagnoseProjectionPolicy,
  goalFrontierProjectionLine,
  goalListView,
  machineSignal,
  openCount,
  renderDiagnosisMarkdown,
  schedulerHintLine,
} from "../../loopx/control_plane/status/diagnose_projection_policy.ts";

test("openCount, compactTextSignals, and machineSignal match Python semantics", () => {
  assert.equal(openCount({open_count: true, items: [{text: "a"}]}), 1);
  assert.equal(openCount({open: 4}), 4);

  assert.deepEqual(compactTextSignals([" a ", "", "b", "c", "d"], 2), {
    items: ["a", "b"],
    truncated: true,
    total_count: 4,
  });

  assert.equal(machineSignal({ok: false}, null, {}), "status_health_attention");
  assert.equal(machineSignal({ok: true}, null, {}), "not_connected_or_not_projected");
  assert.equal(machineSignal({ok: true}, {goal_id: "g1"}, {ok: false}), "quota_attention");
  assert.equal(
    machineSignal({ok: true}, {goal_id: "g1", user_todos: {open_count: 1}}, {ok: true}),
    "user_or_controller_attention",
  );
  assert.equal(
    machineSignal({ok: true}, {goal_id: "g1"}, {ok: true, self_repair_allowed: true}),
    "self_repair_attention",
  );
  assert.equal(
    machineSignal({ok: true}, {goal_id: "g1"}, {ok: true, should_run: true}),
    "agent_work_attention",
  );
  assert.equal(
    machineSignal({ok: true}, {goal_id: "g1", waiting_on: "external_evidence"}, {ok: true}),
    "external_evidence_attention",
  );
});

test("compactInteractionContract, goalListView, and compactSchedulerHint do not mutate inputs", () => {
  const sourceAgent = {
    required_reads: ["GOAL.md"],
    action_portfolio_ref: "drop",
    suggested_action_count: 2,
  };
  const sourceCli = {
    command: "loopx status",
    selection_policy_ref: "drop",
    selection_command: "drop",
  };
  const compacted = compactInteractionContract({
    agent_channel: sourceAgent,
    cli_channel: sourceCli,
  });
  assert.equal("action_portfolio_ref" in sourceAgent, true);
  assert.deepEqual(compacted.agent_channel, {required_reads: ["GOAL.md"]});
  assert.deepEqual(compacted.cli_channel, {command: "loopx status"});

  const overview = goalListView({goal_id: "g1", interaction_contract: compacted}, true);
  assert.deepEqual(overview.interaction_contract, {
    agent_channel: {},
    cli_channel: {command: "loopx status"},
  });

  const hint = compactSchedulerHint({
    action: "hold",
    cadence_class: "idle",
    reason: "no new work",
    app_automation: {
      apply: "none",
      host_action: "keep",
      recommended_rrule: "FREQ=HOURLY",
      stateful_backoff: {current_rrule: "FREQ=HOURLY", apply_needed: false},
      no_spend_for_cadence_change: true,
    },
    unchanged_poll: {
      final_quota_replan_check_enabled: true,
      final_quota_replan_check_action: "none",
    },
    reset_policy: {reset_token: "tok-1", app_automation_initial_rrule: "FREQ=MINUTELY"},
  });
  assert.equal("app_automation" in hint, true);
  assert.equal("codex_app" in hint, false);
  const line = schedulerHintLine(hint);
  assert.ok(line && line.includes("app_automation_apply=none"));

  const quotaSignals = compactQuotaSignals({
    ok: true,
    should_run: false,
    scheduler_hint: {
      action: "hold",
      codex_app: {apply: "none"},
    },
  });
  assert.equal(quotaSignals.action_required, false);
  assert.equal(quotaSignals.open_count, 0);
  assert.ok(quotaSignals.scheduler_hint);
});

test("goalFrontierProjectionLine and renderDiagnosisMarkdown match Python parity", () => {
  const frontierLine = goalFrontierProjectionLine({
    replan_required: false,
    normalized_progress: {user_open_count: 1, agent_open_count: 0},
    acceptance_gaps: ["gap-1"],
    autonomy_blockers: [],
  });
  assert.ok(frontierLine && frontierLine.includes("replan_required=False"));
  assert.ok(frontierLine && frontierLine.includes("acceptance_gaps=1"));

  const md = renderDiagnosisMarkdown(
    {
      ok: false,
      packet_kind: "agent_reasoning_evidence_packet",
      agent_must_reason: true,
      registry: "registry.json",
      runtime_root: "rt",
      selected_goal_id: "g1",
      goal_count: 2,
      goal_packet_count: 1,
      run_count: 5,
      selected: {
        machine_signal: "user_or_controller_attention",
        status: "blocked",
        waiting_on: "operator",
        severity: "high",
        recommended_action: "Ask | operator",
        user_question: "Confirm?",
        todo_evidence: {user_open_count: 1, agent_open_count: 0, first_user_todo: "Approve"},
        quota_signals: {
          state: "hold",
          should_run: false,
          action_required: true,
          open_count: 1,
          goal_frontier_projection: {
            replan_required: false,
            normalized_progress: {user_open_count: 1, agent_open_count: 0},
            acceptance_gaps: ["gap-1"],
            autonomy_blockers: [],
          },
        },
        orphaned_goal_state: {
          reason: "orphan",
          state_file_routes: ["ACTIVE_GOAL_STATE.md"],
          forbidden_until_resolved: ["bootstrap"],
        },
      },
      status_summary: {
        contract_errors: ["err-1"],
        contract_errors_truncated: true,
        contract_errors_total_count: 4,
      },
      goals: [
        {
          goal_id: "g1",
          machine_signal: "user_or_controller_attention",
          todo_evidence: {user_open_count: 1, agent_open_count: 0},
        },
      ],
    },
    "DEFAULT_PROMPT",
  );
  assert.match(md, /Ask \\\| operator/);
  assert.match(md, /goal_frontier_projection: replan_required=False/);
  assert.match(md, /contract_errors_truncated: total=4/);
  assert.match(md, /## Orphaned Goal State/);
  assert.match(md, /DEFAULT_PROMPT/);

  assert.throws(
    () => evaluateDiagnoseProjectionPolicy({operation: "invalid_op"}),
    /unsupported diagnose projection operation/,
  );
});
