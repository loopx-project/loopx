import assert from "node:assert/strict";
import test from "node:test";

import {
  createEffectRuntimeHandlers,
  dispatchEffectRuntimeMethod,
} from "../../loopx/control_plane/effect_runtime_handlers.ts";
import {
  attentionPacketKey,
  compactInteractionContract,
  compactQuotaSignals,
  compactSchedulerHint,
  compactTextSignals,
  DIAGNOSE_PROJECTION_POLICY_REQUEST_SCHEMA,
  DIAGNOSE_PROJECTION_POLICY_RESULT_SCHEMA,
  evaluateDiagnoseProjectionPolicy,
  firstAgentTodoText,
  firstText,
  firstUserQuestion,
  diagnosisTargets,
  goalListView,
  isSyntheticContractItem,
  machineSignal,
  openCount,
  scopedContractFailedGoalIds,
  unregisteredGoalIds,
} from "../../loopx/control_plane/status/diagnose_projection_policy.ts";

const handlers = createEffectRuntimeHandlers({
  fingerprint: "test-fingerprint",
  requestShutdown: () => undefined,
});

test("signal compaction, open count bool exclusion, and goal-id extraction match Python parity", () => {
  assert.deepEqual(compactTextSignals([" a ", "", "b", "c", "d"], 2), {
    items: ["a", "b"],
    truncated: true,
    total_count: 4,
  });
  assert.equal(openCount({ open_count: true, items: [{ text: "a" }] }), 1);
  assert.equal(openCount({ open: 4 }), 4);
  assert.equal(
    firstText({ first_open_items: [{ text: "" }], backlog_items: [{ text: "b1" }] }),
    "b1",
  );
  assert.equal(
    firstAgentTodoText(
      { agent_lane_next_action: { title: "Claim next" } },
      { first_executable_items: [{ text: "Fallback" }] },
    ),
    "Claim next",
  );
  assert.deepEqual(
    diagnosisTargets(
      {
        attention_queue: {
          items: [
            { goal_id: "g1" },
            { goal_id: "g1" },
            { goal_id: "g2" },
            { goal_id: "g3" },
          ],
        },
      },
      null,
      2,
    ).map(t => t.goal_id),
    ["g1", "g2"],
  );
  assert.deepEqual(
    unregisteredGoalIds({
      run_history: {
        goals: [
          { id: "g-reg", registry_member: true },
          { id: "g-orphan", registry_member: false },
        ],
      },
    }),
    ["g-orphan"],
  );
});

test("machineSignal precedence, scheduler hint compaction, and non-mutating overview view", () => {
  assert.equal(machineSignal({ ok: false }, { goal_id: "g1" }, {}), "status_health_attention");
  assert.equal(machineSignal({ ok: true }, null, {}), "not_connected_or_not_projected");
  assert.equal(machineSignal({ ok: true }, { goal_id: "g1" }, { ok: false }), "quota_attention");
  assert.equal(
    machineSignal({ ok: true }, { goal_id: "g1", user_todos: { open: 1 } }, { ok: true }),
    "user_or_controller_attention",
  );
  assert.equal(
    machineSignal({ ok: true }, { goal_id: "g1" }, { ok: true, self_repair_allowed: true }),
    "self_repair_attention",
  );
  assert.equal(
    machineSignal({ ok: true }, { goal_id: "g1" }, { ok: true, should_run: true }),
    "agent_work_attention",
  );
  assert.equal(
    machineSignal(
      { ok: true },
      { goal_id: "g1", waiting_on: "external_evidence" },
      { ok: true, should_run: false },
    ),
    "external_evidence_attention",
  );

  assert.equal(
    isSyntheticContractItem({ goal_id: "loopx-contract", source: "contract" }),
    true,
  );
  assert.equal(
    isSyntheticContractItem({ goal_id: "loopx-contract", source: "run_history" }),
    false,
  );
  assert.deepEqual(
    attentionPacketKey({ goal_id: "loopx-contract", source: "contract" }),
    [true, "loopx-contract"],
  );
  assert.deepEqual(
    diagnosisTargets(
      {
        attention_queue: {
          items: [
            { goal_id: "loopx-contract", source: "contract" },
            { goal_id: "loopx-contract", source: "run_history", status: "first" },
            { goal_id: "loopx-contract", source: "run_history", status: "second" },
          ],
        },
      },
      "loopx-contract", 1,
    )[0].item,
    { goal_id: "loopx-contract", source: "run_history", status: "second" },
  );

  const scopedStatus = {
    ok: false,
    global_registry: { available: true, ok: true },
    contract: {
      ok: false,
      errors: ["bad-goal failed"],
      global_errors: [],
      error_diagnostics: [
        {
          schema_version: "loopx_contract_error_diagnostic_v0",
          scope: "goal",
          goal_id: "bad-goal",
          message: "bad-goal failed",
        },
      ],
    },
    run_history: {
      goals: [
        { id: "bad-goal", registry_member: true },
        { id: "healthy-goal", registry_member: true },
      ],
    },
  };
  assert.deepEqual(scopedContractFailedGoalIds(scopedStatus), ["bad-goal"]);
  assert.equal(
    machineSignal(
      scopedStatus,
      { goal_id: "healthy-goal" },
      { ok: true, should_run: true },
    ),
    "agent_work_attention",
  );
  assert.equal(
    machineSignal(
      scopedStatus,
      { goal_id: "bad-goal" },
      { ok: true, should_run: true },
    ),
    "status_health_attention",
  );

  assert.equal(
    firstUserQuestion({ operator_question: "Approve?" }, { gate_prompt: "Fallback?" }),
    "Approve?",
  );

  const hint = compactSchedulerHint({
    action: "hold",
    cadence_class: "idle",
    reason: "quiet",
    app_automation: {
      apply: "none",
      host_action: "keep",
      recommended_rrule: "FREQ=HOURLY",
      stateful_backoff: { current_rrule: "FREQ=HOURLY", apply_needed: false },
      no_spend_for_cadence_change: true,
    },
    unchanged_poll: { final_quota_replan_check_enabled: true },
    reset_policy: { reset_token: "tok", app_automation_initial_rrule: "FREQ=MINUTELY" },
  });
  assert.equal(hint.schema_version, "diagnose_scheduler_hint_summary_v0");
  assert.equal("app_automation" in hint, true);
  assert.equal("codex_app" in hint, false);

  const signals = compactQuotaSignals({
    ok: true,
    decision: "run",
    should_run: true,
    ignored_extra_field: "drop",
    scheduler_hint: { action: "hold", codex_app: { apply: "update" } },
  });
  assert.equal("ignored_extra_field" in signals, false);
  assert.equal(signals.action_required, false);
  assert.equal(signals.open_count, 0);
  assert.equal(
    "codex_app" in (signals.scheduler_hint as Record<string, unknown>),
    true,
  );

  const sourceAgent = {
    required_reads: ["GOAL.md"],
    action_portfolio_ref: "drop",
    suggested_action_count: 2,
  };
  const compacted = compactInteractionContract({
    agent_channel: sourceAgent,
    cli_channel: { command: "loopx status", selection_policy_ref: "drop" },
  });
  assert.equal("action_portfolio_ref" in sourceAgent, true);
  assert.deepEqual(compacted.agent_channel, { required_reads: ["GOAL.md"] });
  assert.deepEqual(compacted.cli_channel, { command: "loopx status" });

  const overview = goalListView({ goal_id: "g1", interaction_contract: compacted }, true);
  assert.deepEqual(
    (overview.interaction_contract as Record<string, unknown>).agent_channel,
    {},
  );
  assert.deepEqual(
    (compacted.agent_channel as Record<string, unknown>).required_reads,
    ["GOAL.md"],
  );
});

test("status.diagnose_projection.project handler dispatches and fails closed", async () => {
  const response = (await dispatchEffectRuntimeMethod(
    handlers,
    "status.diagnose_projection.project",
    {
      schema_version: DIAGNOSE_PROJECTION_POLICY_REQUEST_SCHEMA,
      operation: "project_goals", status_ok: true, failed_goals: null,
      rows: [{ item: { goal_id: "g1" }, quota: { ok: true, should_run: true } }],
    },
  )) as { schema_version: string; packets: { machine_signal: string }[] };
  assert.equal(response.schema_version, DIAGNOSE_PROJECTION_POLICY_RESULT_SCHEMA);
  assert.equal(response.packets[0].machine_signal, "agent_work_attention");

  assert.throws(
    () =>
      evaluateDiagnoseProjectionPolicy({
        schema_version: "wrong_v0",
        operation: "open_count",
        summary: {},
      }),
    /schema mismatch/,
  );
  assert.throws(
    () =>
      evaluateDiagnoseProjectionPolicy({
        schema_version: DIAGNOSE_PROJECTION_POLICY_REQUEST_SCHEMA,
        operation: "machine_signal",
      }),
    /unsupported diagnose projection operation/,
  );
});
