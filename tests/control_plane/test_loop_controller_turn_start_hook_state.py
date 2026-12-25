from __future__ import annotations

from typing import Any

from loopx.control_plane.quota.turn_envelope import compose_turn_decision
from loopx.control_plane.turn_driver.loop_controller import (
    ScheduledTurnCheck,
    resolve_validated_progress_continuation_step,
    scheduled_turn_followups,
    turn_start_hook_facts,
)


def _hook_dispatch_rows(flags: list[Any], *, uncertain: bool = False) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "schema_version": "loopx_turn_start_capability_hook_dispatch_v1",
        "phase": "turn_start",
        "registered_count": len(flags),
        "invoked_count": len(flags),
        "results": [
            {
                "schema_version": "loopx_turn_start_capability_hook_result_v0",
                "hook_id": f"test.turn_start_hook_{idx}",
                "capability_id": f"test-capability-{idx}",
                "phase": "turn_start",
                "status": "error" if flag is None else "ok",
                "local_private_state_mutated": flag,
            }
            for idx, flag in enumerate(flags)
        ],
    }
    if uncertain:
        payload["uncertain_local_effects"] = True
    return payload


def _hook_dispatch(*, mutated: bool = True, uncertain: bool = False) -> dict[str, Any]:
    return _hook_dispatch_rows([mutated], uncertain=uncertain)


def _replan_guard(goal_id: str, agent_id: str, obligation_id: str, context_id: str) -> dict[str, Any]:
    return compose_turn_decision(
        {
            "ok": True,
            "goal_id": goal_id,
            "agent_id": agent_id,
            "agent_identity": {"agent_id": agent_id, "registered_agents": [agent_id]},
            "decision": "run",
            "should_run": True,
            "effective_action": "autonomous_replan_required",
            "state": "eligible",
            "reason": "autonomous replan required",
            "normal_delivery_allowed": False,
            "recovery_delivery_allowed": False,
            "self_repair_allowed": False,
            "capability_repair_allowed": False,
            "workspace_repair_allowed": False,
            "safe_bypass_allowed": False,
            "safe_bypass_kind": None,
            "blocked_action_scope": None,
            "scheduler_hint": {
                "action": "run_now",
                "execution_context": {"valid": True, "scheduler_owner": "outer_controller"},
            },
            "interaction_contract": {
                "schema_version": "loopx_interaction_contract_v0",
                "mode": "autonomous_replan_required",
                "agent_channel": {
                    "primary_action": "Settle autonomous replan.",
                    "delivery_allowed": True,
                    "must_attempt": True,
                    "quiet_noop_allowed": False,
                    "required_reads": [],
                },
                "cli_channel": {"next_cli_actions": []},
                "user_channel": {"action_required": False, "notify": "DONT_NOTIFY"},
            },
            "autonomous_replan_obligation": {
                "required": True,
                "obligation_id": obligation_id,
                "replan_context": {"context_id": context_id},
            },
            "replan_action_packet": {
                "obligation_id": obligation_id,
                "stride_control": {
                    "reference_obligation_id": obligation_id,
                    "reference_context_id": context_id,
                },
            },
        }
    )


def test_replan_wait_stop_allows_turn_start_hook_local_state_only_with_unspent_journal() -> None:
    goal_id = "goal-replan-wait"
    agent_id = "agent-replan-wait"
    obligation_id = "replan-wait-0001"
    turn_instance_id = "managed-session.replan.wait01"
    turn_key = "sha256:" + "b" * 64
    effect_id = f"{goal_id}:{agent_id}:autonomous_replan:{obligation_id}:{turn_instance_id}"
    guard = _replan_guard(goal_id, agent_id, obligation_id, "replan-context-wait-1")
    receipt = {
        "ok": True,
        "schema_version": "loopx_turn_receipt_validation_v0",
        "turn_key": turn_key,
        "lineage": {
            "goal_id": goal_id,
            "agent_id": agent_id,
            "todo_id": "",
            "replan_obligation_id": obligation_id,
        },
        "settlement_effect_id": effect_id,
        "result_kind": "wait",
        "completed_phases": ["host_execute", "typed_result"],
        "failed_phase": None,
        "status": "stopped",
        "next_phase": None,
        "commit_eligibility": {"writeback": False, "quota_spend": False, "scheduler_ack": False},
        "errors": [],
    }
    execution: dict[str, Any] = {
        "ok": True,
        "schema_version": "loopx_turn_execution_v0",
        "mode": "run_once",
        "dry_run": False,
        "replayed": False,
        "execution_mode": "isolated-headless",
        "resume_turn_key": turn_key,
        "status": "stopped",
        "result_kind": "wait",
        "quota_slot_spend_count": 0,
        "receipt": receipt,
        "effects": {
            "host_invoked": True,
            "state_written": True,
            "quota_spent": False,
            "scheduler_acknowledged": False,
        },
        "turn_start_capability_hook_dispatch": _hook_dispatch(mutated=True),
    }
    stop_obs: dict[str, Any] = {
        "turn_key": turn_key,
        "receipt": receipt,
        "identity": {
            "schema_version": "quota_settlement_identity_v1",
            "effect_id": effect_id,
            "goal_id": goal_id,
            "agent_id": agent_id,
            "turn_instance_id": turn_instance_id,
            "binding_kind": "autonomous_replan",
            "binding_id": obligation_id,
            "replan_obligation_id": obligation_id,
        },
        "request_instance": turn_instance_id,
        "inspection": {
            "schema_version": "loopx_turn_journal_inspection_v1",
            "journal_consistent": True,
            "replay_legal": True,
            "journal_status": "stopped",
            "turn_key_matches": True,
            "goal_matches": True,
            "owner_matches": True,
            "recorded_effects": {
                "host_invoked": True,
                "state_written": False,
                "quota_spent": False,
                "scheduler_acknowledged": False,
            },
        },
    }
    actor = {"goal_id": goal_id, "agent_id": agent_id}
    assert scheduled_turn_followups(
        guard,
        [ScheduledTurnCheck(execution, stop_observation=stop_obs)],
        actor=actor,
        obligation=obligation_id,
        wait_count=1,
    ) == [{"recheck_after_seconds": 60}]
    for flags in ([True, False], [False, True]):
        assert scheduled_turn_followups(
            guard,
            [ScheduledTurnCheck({**execution, "turn_start_capability_hook_dispatch": _hook_dispatch_rows(flags)}, stop_observation=stop_obs)],
            actor=actor,
            obligation=obligation_id,
            wait_count=1,
        ) == [{"recheck_after_seconds": 60}]

    # Fail closed: missing journal proof, uncertain hook, unmutated hook, any unknown/null row, or journal state_written=True.
    refused = [
        ScheduledTurnCheck(execution, stop_observation=None),
        ScheduledTurnCheck({**execution, "turn_start_capability_hook_dispatch": _hook_dispatch(mutated=False)}, stop_observation=stop_obs),
        ScheduledTurnCheck({**execution, "turn_start_capability_hook_dispatch": _hook_dispatch(mutated=True, uncertain=True)}, stop_observation=stop_obs),
        ScheduledTurnCheck({**execution, "turn_start_capability_hook_dispatch": _hook_dispatch_rows([True, None])}, stop_observation=stop_obs),
        ScheduledTurnCheck({**execution, "turn_start_capability_hook_dispatch": _hook_dispatch_rows([None, True])}, stop_observation=stop_obs),
        ScheduledTurnCheck({**execution, "turn_start_capability_hook_dispatch": _hook_dispatch_rows([None])}, stop_observation=stop_obs),
        ScheduledTurnCheck(
            execution,
            stop_observation={
                **stop_obs,
                "inspection": {
                    **stop_obs["inspection"],
                    "recorded_effects": {**stop_obs["inspection"]["recorded_effects"], "state_written": True},
                },
            },
        ),
    ]
    assert scheduled_turn_followups(
        guard, refused, actor=actor, obligation=obligation_id, wait_count=1
    ) == [{}] * len(refused)


def test_registered_watch_wait_allows_turn_start_hook_local_state_only_with_unspent_journal() -> None:
    goal_id = "goal-watch-hook"
    agent_id = "agent-watch-hook"
    todo_id = "todo_watch_hook_01"
    turn_instance_id = "managed-session.monitor.watch01"
    turn_key = "sha256:" + "c" * 64
    effect_id = f"{goal_id}:{agent_id}:{todo_id}:{turn_instance_id}"
    watch_source = {
        "todo_id": todo_id,
        "target_key": "watch-queue-01",
        "next_due_at": "2026-12-16T18:00:00Z",
        "cadence": "30m",
        "action_kind": "monitor",
    }
    guard = compose_turn_decision(
        {
            "ok": True,
            "goal_id": goal_id,
            "agent_id": agent_id,
            "agent_identity": {"agent_id": agent_id, "registered_agents": [agent_id]},
            "decision": "run",
            "should_run": True,
            "effective_action": "normal_run",
            "state": "eligible",
            "reason": "watch due",
            "normal_delivery_allowed": True,
            "recovery_delivery_allowed": False,
            "self_repair_allowed": False,
            "capability_repair_allowed": False,
            "workspace_repair_allowed": False,
            "safe_bypass_allowed": False,
            "safe_bypass_kind": None,
            "blocked_action_scope": None,
            "scheduler_hint": {
                "action": "run_now",
                "execution_context": {"valid": True, "scheduler_owner": "outer_controller"},
            },
            "selected_todo": {
                "todo_id": todo_id,
                "task_class": "continuous_monitor",
                "status": "open",
                "claimed_by": agent_id,
                "target_key": watch_source["target_key"],
                "next_due_at": watch_source["next_due_at"],
                "text": "[P2] Watch queue.",
            },
            "interaction_contract": {
                "schema_version": "loopx_interaction_contract_v0",
                "mode": "normal_run",
                "agent_channel": {
                    "primary_action": "Run watch.",
                    "delivery_allowed": True,
                    "must_attempt": True,
                    "quiet_noop_allowed": False,
                    "required_reads": [],
                },
                "cli_channel": {"next_cli_actions": []},
                "user_channel": {"action_required": False, "notify": "DONT_NOTIFY"},
            },
        }
    )
    receipt = {
        "ok": True,
        "schema_version": "loopx_turn_receipt_validation_v0",
        "turn_key": turn_key,
        "lineage": {"goal_id": goal_id, "agent_id": agent_id, "todo_id": todo_id},
        "settlement_effect_id": effect_id,
        "result_kind": "wait",
        "completed_phases": ["host_execute", "typed_result"],
        "failed_phase": None,
        "status": "stopped",
        "next_phase": None,
        "commit_eligibility": {"writeback": False, "quota_spend": False, "scheduler_ack": False},
        "errors": [],
    }
    execution: dict[str, Any] = {
        "ok": True,
        "schema_version": "loopx_turn_execution_v0",
        "mode": "run_once",
        "dry_run": False,
        "replayed": False,
        "execution_mode": "isolated-headless",
        "resume_turn_key": turn_key,
        "status": "stopped",
        "result_kind": "wait",
        "quota_slot_spend_count": 0,
        "host": {"kind": "codex-app-server", "executable": "built-in"},
        "scheduler": {"completed": False},
        "receipt": receipt,
        "effects": {
            "host_invoked": True,
            "state_written": True,
            "quota_spent": False,
            "scheduler_acknowledged": False,
        },
        "turn_start_capability_hook_dispatch": _hook_dispatch(mutated=True),
    }
    journal_obs: dict[str, Any] = {
        "turn_key": turn_key,
        "receipt": receipt,
        "identity": {
            "schema_version": "quota_settlement_identity_v1",
            "effect_id": effect_id,
            "goal_id": goal_id,
            "agent_id": agent_id,
            "todo_id": todo_id,
            "turn_instance_id": turn_instance_id,
            "binding_kind": "todo",
            "binding_id": todo_id,
        },
        "request_instance": turn_instance_id,
        "inspection": {
            "schema_version": "loopx_turn_journal_inspection_v1",
            "journal_consistent": True,
            "replay_legal": True,
            "journal_status": "stopped",
            "turn_key_matches": True,
            "goal_matches": True,
            "owner_matches": True,
            "recorded_effects": {
                "host_invoked": True,
                "state_written": False,
                "quota_spent": False,
                "scheduler_acknowledged": False,
            },
        },
    }
    watch_obs = {"source": watch_source, "host": "codex-app-server", "journal": journal_obs}
    actor = {"goal_id": goal_id, "agent_id": agent_id}
    assert scheduled_turn_followups(
        guard, [ScheduledTurnCheck(execution, watch_observation=watch_obs)], actor=actor
    ) == [{"next_window": True}]
    for flags in ([True, False], [False, True]):
        assert scheduled_turn_followups(
            guard,
            [ScheduledTurnCheck({**execution, "turn_start_capability_hook_dispatch": _hook_dispatch_rows(flags)}, watch_observation=watch_obs)],
            actor=actor,
        ) == [{"next_window": True}]

    refused = [
        ScheduledTurnCheck(execution, watch_observation={"source": watch_source, "host": "codex-app-server"}),
        ScheduledTurnCheck({**execution, "turn_start_capability_hook_dispatch": _hook_dispatch(mutated=False)}, watch_observation=watch_obs),
        ScheduledTurnCheck({**execution, "turn_start_capability_hook_dispatch": _hook_dispatch_rows([True, None])}, watch_observation=watch_obs),
        ScheduledTurnCheck({**execution, "turn_start_capability_hook_dispatch": _hook_dispatch_rows([None, True])}, watch_observation=watch_obs),
        ScheduledTurnCheck({**execution, "turn_start_capability_hook_dispatch": _hook_dispatch_rows([None])}, watch_observation=watch_obs),
        ScheduledTurnCheck(
            execution,
            watch_observation={
                **watch_obs,
                "journal": {
                    **journal_obs,
                    "inspection": {
                        **journal_obs["inspection"],
                        "recorded_effects": {**journal_obs["inspection"]["recorded_effects"], "state_written": True},
                    },
                },
            },
        ),
    ]
    assert scheduled_turn_followups(guard, refused, actor=actor) == [{}] * len(refused)


def test_wait_stop_projects_uncertain_turn_start_hook_failures_across_python_ts_boundary() -> None:
    goal_id = "goal-wait-hook-failure"
    agent_id = "agent-wait-hook-failure"
    todo_id = "todo_wait_hook_failure"
    turn_instance_id = "managed-session.advancement.wait_hook_failure"
    turn_key = "sha256:" + "d" * 64
    effect_id = f"{goal_id}:{agent_id}:{todo_id}:{turn_instance_id}"
    receipt = {
        "ok": True,
        "schema_version": "loopx_turn_receipt_validation_v0",
        "turn_key": turn_key,
        "lineage": {"goal_id": goal_id, "agent_id": agent_id, "todo_id": todo_id},
        "settlement_effect_id": effect_id,
        "result_kind": "wait",
        "completed_phases": ["host_execute", "typed_result", "validation"],
        "failed_phase": None,
        "status": "stopped",
        "next_phase": None,
        "commit_eligibility": {"writeback": False, "quota_spend": False, "scheduler_ack": False},
        "errors": [],
    }
    dispatch: dict[str, Any] = {
        "schema_version": "loopx_turn_start_capability_hook_dispatch_v1",
        "phase": "turn_start",
        "registered_count": 2,
        "invoked_count": 1,
        "uncertain_local_effects": True,
        "results": [
            {
                "schema_version": "loopx_turn_start_capability_hook_result_v0",
                "hook_id": "test.ok_hook",
                "capability_id": "test-cap",
                "phase": "turn_start",
                "status": "ok",
                "local_private_state_mutated": False,
                "external_writes_performed": False,
            }
        ],
        "failures": [
            {
                "hook_id": "test.failing_hook",
                "capability_id": "test-cap-fail",
                "error_code": "contract_rejected",
                "provider_payload": "must-not-cross-wire",
            }
        ],
    }
    execution: dict[str, Any] = {
        "ok": True,
        "schema_version": "loopx_turn_execution_v0",
        "mode": "run_once",
        "dry_run": False,
        "replayed": False,
        "execution_mode": "isolated-headless",
        "resume_turn_key": turn_key,
        "status": "stopped",
        "result_kind": "wait",
        "quota_slot_spend_count": 0,
        "receipt": receipt,
        "effects": {
            "host_invoked": True,
            "state_written": None,
            "quota_spent": False,
            "scheduler_acknowledged": False,
        },
        "turn_start_capability_hook_dispatch": dispatch,
    }
    projected = turn_start_hook_facts(execution)["turn_start_capability_hook_dispatch"]
    assert projected["failures"] == [{"hook_id": "test.failing_hook", "error_code": "contract_rejected"}]
    assert turn_start_hook_facts(execution, retry=True)["turn_start_capability_hook_dispatch"]["failures"] is None

    stop_observation: dict[str, Any] = {
        "turn_key": turn_key,
        "receipt": receipt,
        "identity": {
            "schema_version": "quota_settlement_identity_v1",
            "effect_id": effect_id,
            "goal_id": goal_id,
            "agent_id": agent_id,
            "todo_id": todo_id,
            "turn_instance_id": turn_instance_id,
            "binding_kind": "todo",
            "binding_id": todo_id,
        },
        "request_instance": turn_instance_id,
        "inspection": {
            "schema_version": "loopx_turn_journal_inspection_v1",
            "journal_consistent": True,
            "replay_legal": True,
            "journal_status": "stopped",
            "turn_key_matches": True,
            "goal_matches": True,
            "owner_matches": True,
            "recorded_effects": {
                "host_invoked": True,
                "state_written": False,
                "quota_spent": False,
                "scheduler_acknowledged": False,
            },
        },
    }
    stopped_receipts: list[Any] = []
    step = resolve_validated_progress_continuation_step(
        prior_executions=[execution],
        lineage={"goal_id": goal_id, "agent_id": agent_id, "todo_id": todo_id},
        max_turns=None,
        decision_builder=lambda: None,
        on_stop=stopped_receipts.append,
        stop_observation=stop_observation,
        allow_host_execution_preparation=True,
    )
    assert step is None
    assert len(stopped_receipts) == 1
    assert stopped_receipts[0].turn_key == turn_key

    for bad_failures in ([], "bad", [{"hook_id": "only_hook"}], [{"error_code": "only_code"}]):
        bad_exec = {
            **execution,
            "turn_start_capability_hook_dispatch": {**dispatch, "failures": bad_failures},
        }
        bad_stops: list[Any] = []
        resolve_validated_progress_continuation_step(
            prior_executions=[bad_exec],
            lineage={"goal_id": goal_id, "agent_id": agent_id, "todo_id": todo_id},
            max_turns=None,
            decision_builder=lambda: None,
            on_stop=bad_stops.append,
            stop_observation=stop_observation,
            allow_host_execution_preparation=True,
        )
        assert bad_stops == []
