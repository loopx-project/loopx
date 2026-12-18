import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import test from "node:test";
import {
  buildTurnEnvelope,
  evaluateTurnEnvelope,
  turnEnvelopeRoute,
} from "../../loopx/control_plane/quota/turn_envelope.ts";
import type { JsonObject } from "../../loopx/control_plane/runtime_decode.ts";
import { controllerRequest } from "../../loopx/control_plane/turn_driver/loop_controller.ts";
import {
  decideNextExecutionAction,
  HOST_EXECUTION_CAPABILITIES_SCHEMA_VERSION,
  NEXT_EXECUTION_ACTION_SCHEMA_VERSION,
  resolveHostExecutionCapabilities,
} from "../../loopx/control_plane/turn_driver/next_execution_action.ts";

const TURN_KEY = "sha256:" + "a".repeat(64);

test("resolveHostExecutionCapabilities distinguishes Codex, Pi/OAR, and CLI hosts", () => {
  const codex = resolveHostExecutionCapabilities({
    host: "codex-app-server",
    executor_id: "codex",
  });
  assert.equal(codex.schema_version, HOST_EXECUTION_CAPABILITIES_SCHEMA_VERSION);
  assert.equal(codex.host_id, "codex-app-server");
  assert.equal(codex.executor_id, "codex");
  assert.equal(codex.integration_tier, "orchestrated_app");
  assert.equal(codex.supports_idle_thread_non_execution_proof, true);
  assert.equal(codex.supports_native_account_auth_retry, true);
  assert.equal(codex.supports_registered_watch_lane, true);
  assert.equal(codex.supports_executor_handoff, true);
  assert.equal(codex.supports_directory_bound_opening_worktree, false);
  assert.equal(codex.supports_settlement_only_resume, true);

  const pi = resolveHostExecutionCapabilities({
    host: "oar",
    executor_id: "pi",
  });
  assert.equal(pi.host_id, "oar");
  assert.equal(pi.executor_id, "pi");
  assert.equal(pi.integration_tier, "boundary_cli");
  assert.equal(pi.supports_idle_thread_non_execution_proof, false);
  assert.equal(pi.supports_native_account_auth_retry, false);
  assert.equal(pi.supports_registered_watch_lane, false);
  assert.equal(pi.supports_executor_handoff, true);
  assert.equal(pi.supports_directory_bound_opening_worktree, true);
  assert.equal(pi.supports_settlement_only_resume, true);

  const genericCli = resolveHostExecutionCapabilities({
    host: "generic-cli",
  });
  assert.equal(genericCli.host_id, "generic-cli");
  assert.equal(genericCli.supports_idle_thread_non_execution_proof, false);
  assert.equal(genericCli.supports_native_account_auth_retry, false);
  assert.equal(genericCli.supports_registered_watch_lane, false);
  assert.equal(genericCli.supports_executor_handoff, false);
  assert.equal(genericCli.supports_directory_bound_opening_worktree, false);
});

test("decideNextExecutionAction gates pre-start retries by Codex vs Pi/OAR host capabilities", () => {
  const obligation = "replan-obl-1";
  const replanOp =
    "replan." + createHash("sha256").update(obligation).digest("hex").slice(0, 40);
  const actor = {
    schema_version: "loopx_managed_session_actor_v0",
    goal_id: "goal-1",
    goal_instance_id: "inst-1",
    agent_id: "worker-a",
    session_id: "1".repeat(32),
    workspace_path: "/repo",
  };
  const makeRequest = (host: string) => ({
    operation: "native_turn",
    work_kind: "native_turn",
    host,
    actor,
    todo_id: null,
    validation_command: null,
    turn_instance_id: `managed-session.${replanOp}`,
  });
  const makeSession = (agentId: string) => ({
    session_id: actor.session_id,
    agent_id: agentId,
    continue_goal: true,
    status: "ready",
    active_turn_id: null,
    upstream_thread_id: "thread-idle-1",
  });
  const failedReplanResponse = {
    native_loopx: {
      ok: false,
      schema_version: "loopx_turn_execution_v0",
      mode: "run_once",
      status: "failed",
      result_kind: "host_failure",
      replayed: false,
      quota_slot_spend_count: 0,
      resume_turn_key: TURN_KEY,
      effects: {
        host_invoked: true,
        state_written: false,
        quota_spent: false,
        scheduler_acknowledged: false,
      },
      receipt: {
        turn_key: TURN_KEY,
        status: "failed",
        result_kind: "host_failure",
        failed_phase: "host_execute",
        completed_phases: [],
        commit_eligibility: {
          writeback: false,
          quota_spend: false,
          scheduler_ack: false,
        },
        lineage: {
          goal_id: actor.goal_id,
          agent_id: actor.agent_id,
          replan_obligation_id: obligation,
        },
      },
    },
  };
  const inspection = {
    schema_version: "loopx_turn_journal_inspection_v1",
    ok: true,
    journal_consistent: true,
    journal_status: "failed",
    goal_matches: true,
    owner_matches: true,
    turn_key_matches: true,
    completed_phases: [],
    recovery_decision: {
      action: "continue",
      retry_failed: true,
      can_continue: true,
      reinvoke_host: true,
      resume_from: "host_execute",
    },
  };

  const codexReq = makeRequest("codex-app-server");
  const codexVerdict = decideNextExecutionAction({
    host: "codex-app-server",
    executor_id: "codex",
    managed_retry: {
      session: makeSession("codex"),
      request: codexReq,
      basis: {
        cooled: true,
        before_start: true,
        obligation,
        journal: "zero_write",
        idle_thread: "thread-idle-1",
        inspection,
        prior: {
          session_id: actor.session_id,
          client_turn_id: `managed.${replanOp}`,
          origin: "native_loopx",
          loopx_execution: true,
          delta_count: 0,
          upstream_turn_id: null,
          status: "completed",
          error_code: null,
          has_error: false,
          loopx_request: codexReq,
          response: failedReplanResponse,
        },
      },
    },
  });
  assert.equal(codexVerdict.schema_version, NEXT_EXECUTION_ACTION_SCHEMA_VERSION);
  assert.equal(codexVerdict.action, "resume_original_turn");
  assert.equal(codexVerdict.preserves_turn_identity, true);

  const piReq = makeRequest("oar");
  const piVerdict = decideNextExecutionAction({
    host: "oar",
    executor_id: "pi",
    managed_retry: {
      session: makeSession("pi"),
      request: piReq,
      basis: {
        cooled: true,
        before_start: true,
        obligation,
        journal: "zero_write",
        idle_thread: "thread-idle-1",
        inspection,
        prior: {
          session_id: actor.session_id,
          client_turn_id: `managed.${replanOp}`,
          origin: "native_loopx",
          loopx_execution: true,
          delta_count: 0,
          upstream_turn_id: null,
          status: "completed",
          error_code: null,
          has_error: false,
          loopx_request: piReq,
          response: failedReplanResponse,
        },
      },
    },
  });
  assert.equal(piVerdict.action, "hold_unknown_effects");
  assert.equal(piVerdict.may_invoke_host, false);
  assert.equal(piVerdict.may_write_state, false);
  assert.equal(piVerdict.may_spend_quota, false);

  // Pre-host lock contention (host_invoked=false, journal=absent) is safe on both Codex and Pi/OAR.
  const advOp = "advancement." + "b".repeat(40);
  const piLockReq = {
    operation: "native_turn",
    work_kind: "native_turn",
    host: "oar",
    actor,
    todo_id: "todo_1",
    validation_command: null,
    turn_instance_id: `managed-session.${advOp}`,
  };
  const piPreHostLockVerdict = decideNextExecutionAction({
    host: "oar",
    executor_id: "pi",
    managed_retry: {
      session: makeSession("pi"),
      request: piLockReq,
      basis: {
        cooled: true,
        before_start: true,
        obligation: null,
        journal: "absent",
        prior: {
          session_id: actor.session_id,
          client_turn_id: `managed.${advOp}`,
          origin: "native_loopx",
          loopx_execution: true,
          automatic_advancement: true,
          delta_count: 0,
          upstream_turn_id: null,
          status: "completed",
          error_code: null,
          has_error: false,
          loopx_request: piLockReq,
          response: {
            native_loopx: {
              ok: false,
              schema_version: "loopx_turn_execution_v0",
              mode: "run_once",
              effects_scope: "current_invocation",
              error_code: "lock_acquire_timeout",
              effects: {
                host_invoked: false,
                state_written: false,
                quota_spent: false,
                scheduler_acknowledged: false,
              },
            },
          },
        },
      },
    },
  });
  assert.equal(piPreHostLockVerdict.action, "resume_original_turn");
});

test("controllerRequest next_execution_action covers all 6 actions and boundary holds", () => {
  const call = (params: Record<string, unknown>) => {
    const res = controllerRequest({ operation: "next_execution_action", ...params });
    assert.equal(res.ok, true);
    return res.value as Record<string, unknown>;
  };

  // 1. wait_for_active_lease
  const leaseWait = call({
    host: "codex-cli",
    decision: {
      should_run: false,
      effective_action: "blocked_wait",
      execution_preparation: {
        state: "blocked_by_conflict",
        reason_code: "todo_lease_conflict",
        todo_id: "todo_leased",
      },
    },
  });
  assert.equal(leaseWait.action, "wait_for_active_lease");
  assert.equal(leaseWait.todo_id, "todo_leased");
  assert.equal(leaseWait.may_invoke_host, false);

  // 2. retry_original_settlement
  const retrySettlement = call({
    host: "oar",
    executor_id: "pi",
    journal_inspection: {
      journal_consistent: true,
      goal_matches: true,
      owner_matches: true,
      turn_key_matches: true,
      journal_status: "in_progress",
      recorded_effects: {
        host_invoked: true,
        state_written: true,
        quota_spent: false,
        scheduler_acknowledged: false,
      },
      recovery_decision: {
        action: "continue",
        can_continue: true,
        reinvoke_host: false,
        resume_from: "quota_spend",
        reason: "resolve_prepared_effect",
      },
    },
  });
  assert.equal(retrySettlement.action, "retry_original_settlement");
  assert.equal(retrySettlement.may_invoke_host, false);
  assert.equal(retrySettlement.may_write_state, false);
  assert.equal(retrySettlement.may_spend_quota, true);
  assert.equal(retrySettlement.preserves_turn_identity, true);

  // 3. hold_unknown_effects
  const unknownEffects = call({
    host: "oar",
    executor_id: "pi",
    journal_inspection: {
      journal_consistent: true,
      goal_matches: true,
      owner_matches: true,
      turn_key_matches: true,
      journal_status: "in_progress",
      recorded_effects: {
        host_invoked: null,
        state_written: false,
        quota_spent: false,
        scheduler_acknowledged: false,
      },
      recovery_decision: {
        action: "blocked",
        can_continue: false,
        reinvoke_host: false,
        resume_from: "host_execute",
        reason: "host_outcome_unknown",
      },
    },
  });
  assert.equal(unknownEffects.action, "hold_unknown_effects");
  assert.equal(unknownEffects.reason_code, "host_outcome_unknown");

  // 4. resume_original_turn
  const resumeTurn = call({
    host: "codex-cli",
    decision: {
      should_run: true,
      effective_action: "normal_run",
      normal_delivery_allowed: true,
    },
    journal_inspection: {
      journal_consistent: true,
      goal_matches: true,
      owner_matches: true,
      turn_key_matches: true,
      journal_status: "failed",
      recorded_effects: {
        host_invoked: true,
        state_written: false,
        quota_spent: false,
        scheduler_acknowledged: false,
      },
      recovery_decision: {
        action: "continue",
        can_continue: true,
        reinvoke_host: true,
        resume_from: "host_execute",
        reason: "retry_failed_phase",
      },
    },
  });
  assert.equal(resumeTurn.action, "resume_original_turn");
  assert.equal(resumeTurn.reinvoke_host, true);
  assert.equal(resumeTurn.preserves_turn_identity, true);

  // 5. replan_on_changed_basis
  const replan = call({
    host: "oar",
    executor_id: "pi",
    decision: {
      should_run: true,
      effective_action: "autonomous_replan_required",
      replan_action_packet: { obligation_id: "obl-123" },
    },
  });
  assert.equal(replan.action, "replan_on_changed_basis");
  assert.equal(replan.replan_obligation_id, "obl-123");

  // 6. admit_new_turn + preserved boundaries
  const fresh = call({
    host: "codex-app-server",
    executor_id: "codex",
    decision: {
      should_run: true,
      effective_action: "normal_run",
      normal_delivery_allowed: true,
      selected_todo: { todo_id: "todo_fresh" },
    },
  });
  assert.equal(fresh.action, "admit_new_turn");
  assert.equal(fresh.selected_todo_id, "todo_fresh");

  assert.equal(
    call({
      host: "codex-cli",
      decision: { should_run: false, effective_action: "throttled_skip" },
    }).boundary_kind,
    "budget",
  );
  assert.equal(
    call({
      host: "codex-cli",
      decision: {
        should_run: true,
        effective_action: "normal_run",
        automation_cadence_readback: {
          eligibility: { eligible_now: false, next_eligible_at_ms: 99999 },
        },
      },
    }).boundary_kind,
    "cadence_interval",
  );
  assert.equal(
    call({
      host: "codex-cli",
      decision: {
        should_run: true,
        effective_action: "agent_workspace_repair",
        workspace_repair_allowed: true,
      },
    }).boundary_kind,
    "workspace",
  );
  assert.equal(
    call({
      host: "codex-cli",
      decision: {
        should_run: false,
        effective_action: "operator_gate_notify",
        requires_user_action: true,
      },
    }).boundary_kind,
    "stop",
  );
});

test("pending periodic-report capability intent reuses canonical route and blocks host/spend while ordinary task admits", () => {
  const makeBaseSource = (): JsonObject => ({
    ok: true,
    goal_id: "goal-turn-envelope",
    agent_id: "agent-ts",
    agent_identity: { agent_id: "agent-ts" },
    decision: "run",
    should_run: true,
    effective_action: "normal_run",
    normal_delivery_allowed: true,
    state: "eligible",
    reason: "one bounded segment is eligible",
    action_required: false,
    open_count: 1,
    recommended_action: "advance one bounded segment",
    selected_todo: {
      todo_id: "todo-1",
      status: "open",
      text: "advance one bounded segment",
      task_repository: "repo",
    },
    interaction_contract: {
      schema_version: "loopx_interaction_contract_v0",
      mode: "bounded_delivery",
      user_channel: { action_required: false, notify: "DONT_NOTIFY" },
      agent_channel: {
        must_attempt: true,
        delivery_allowed: true,
        quiet_noop_allowed: false,
        primary_action: "advance one bounded segment",
      },
      cli_channel: {
        next_cli_actions: ["loopx refresh-state --goal-id goal-turn-envelope"],
        spend_allowed_now: false,
        spend_after_validation: true,
        spend_policy: "spend once after validated writeback",
      },
    },
    work_lane_contract: {
      schema_version: "work_lane_contract_v0",
      must_attempt_work: true,
    },
    goal_boundary: { rule: "stay_in_scope_or_stop", write_scope: ["loopx/**"] },
  });

  const command =
    "loopx periodic-report consume-pending --goal-id goal-turn-envelope --agent-id agent-ts --execute";
  const periodicIntent: JsonObject = {
    schema_version: "pending_capability_intent_projection_v0",
    capability_id: "periodic-report",
    intent_kind: "periodic_report.trigger_evaluation",
    idempotency_key: "periodic-report:fixture",
    intent_digest: "sha256:" + "a".repeat(64),
    goal_id: "goal-turn-envelope",
    agent_id: "agent-ts",
    state: "pending",
    action_kind: "consume_periodic_report_intent",
    action_summary: "Prepare one report",
    command,
    generation_authorized: true,
    external_delivery_authorized: true,
    agent_read_required: true,
  };

  const periodicSource = makeBaseSource();
  periodicSource.effective_action = "governed_capability_intent";
  periodicSource.normal_delivery_allowed = false;
  periodicSource.capability_intent_execution_allowed = true;
  periodicSource.pending_capability_intent = structuredClone(periodicIntent);
  periodicSource.replan_action_packet = {
    schema_version: "fixture-replan",
    obligation_id: "stale-replan-obl",
    decision: "replan",
    writeback_contract: {
      successor_command: "loopx todo add --goal-id goal-turn-envelope",
    },
  };

  // Same signed intent asserted on both turnEnvelopeRoute and decideNextExecutionAction.
  const signedEnvelope = buildTurnEnvelope({
    payload: periodicSource,
    scheduler_execution_args: "",
  });
  const completeDecision = evaluateTurnEnvelope({
    operation: "compose_complete",
    payload: periodicSource,
    scheduler_execution_args: "",
  });

  assert.equal(turnEnvelopeRoute(signedEnvelope), "capability_action_required");

  for (const [carrierName, carrier] of [
    ["signed_envelope_v0", signedEnvelope],
    ["complete_decision_v1", completeDecision],
    ["raw_quota_decision", periodicSource],
  ] as const) {
    const verdict = decideNextExecutionAction({
      host: "codex-app-server",
      executor_id: "codex",
      decision: carrier,
      lease_hold: {
        candidate_todo_ids: ["todo-1"],
        active_lease_todo_ids: ["todo-1"],
      },
    });
    assert.equal(
      verdict.action,
      "capability_action_required",
      `${carrierName} must route to capability_action_required`,
    );
    assert.equal(verdict.reason_code, "governed_capability_intent");
    assert.equal(verdict.may_invoke_host, false);
    assert.equal(verdict.reinvoke_host, false);
    assert.equal(verdict.may_spend_quota, false);
    assert.equal(verdict.may_write_state, false);
    assert.equal(verdict.preserves_turn_identity, false);
    assert.deepEqual(verdict.capability_action, periodicIntent);

    const viaController = controllerRequest({
      operation: "next_execution_action",
      host: "oar",
      executor_id: "pi",
      decision: carrier,
    });
    assert.equal(viaController.ok, true);
    assert.equal(
      (viaController.value as JsonObject).action,
      "capability_action_required",
    );
    assert.equal((viaController.value as JsonObject).may_invoke_host, false);
    assert.equal((viaController.value as JsonObject).reinvoke_host, false);
    assert.equal((viaController.value as JsonObject).may_spend_quota, false);
  }

  // Tampered capability intent fails closed on both turnEnvelopeRoute and decideNextExecutionAction.
  const tamperedEnvelope = structuredClone(signedEnvelope);
  ((tamperedEnvelope.action as JsonObject).capability_intent as JsonObject).goal_id =
    "foreign-goal";
  assert.equal(turnEnvelopeRoute(tamperedEnvelope), "contract_error");
  const tamperedEnvelopeVerdict = decideNextExecutionAction({
    host: "codex-app-server",
    executor_id: "codex",
    decision: tamperedEnvelope,
  });
  assert.equal(tamperedEnvelopeVerdict.action, "hold_boundary");
  assert.equal(tamperedEnvelopeVerdict.reason_code, "envelope_contract_error");
  assert.equal(tamperedEnvelopeVerdict.may_invoke_host, false);
  assert.equal(tamperedEnvelopeVerdict.reinvoke_host, false);
  assert.equal(tamperedEnvelopeVerdict.may_spend_quota, false);

  const tamperedComplete = structuredClone(completeDecision);
  (tamperedComplete.pending_capability_intent as JsonObject).command =
    "loopx turn run-once --execute";
  const tamperedCompleteVerdict = decideNextExecutionAction({
    host: "codex-app-server",
    executor_id: "codex",
    decision: tamperedComplete,
  });
  assert.equal(tamperedCompleteVerdict.action, "hold_boundary");
  assert.equal(tamperedCompleteVerdict.reason_code, "envelope_contract_error");
  assert.equal(tamperedCompleteVerdict.may_invoke_host, false);
  assert.equal(tamperedCompleteVerdict.reinvoke_host, false);
  assert.equal(tamperedCompleteVerdict.may_spend_quota, false);

  // Paired control: ordinary runnable task on the same base fixture still admits a host Turn.
  const ordinarySource = makeBaseSource();
  const ordinaryEnvelope = buildTurnEnvelope({
    payload: ordinarySource,
    scheduler_execution_args: "",
  });
  const ordinaryComplete = evaluateTurnEnvelope({
    operation: "compose_complete",
    payload: ordinarySource,
    scheduler_execution_args: "",
  });
  assert.equal(turnEnvelopeRoute(ordinaryEnvelope), "ready_for_host");
  for (const carrier of [ordinaryEnvelope, ordinaryComplete, ordinarySource]) {
    const ordinaryVerdict = decideNextExecutionAction({
      host: "codex-app-server",
      executor_id: "codex",
      decision: carrier,
    });
    assert.equal(ordinaryVerdict.action, "admit_new_turn");
    assert.equal(ordinaryVerdict.reason_code, "normal_run");
    assert.equal(ordinaryVerdict.may_invoke_host, true);
    assert.equal(ordinaryVerdict.reinvoke_host, true);
    assert.equal(ordinaryVerdict.may_spend_quota, true);
    assert.equal(ordinaryVerdict.may_write_state, true);
    assert.equal(ordinaryVerdict.selected_todo_id, "todo-1");
  }
});
