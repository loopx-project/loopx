from __future__ import annotations

from typing import Any

from loopx.control_plane.quota.turn_envelope import compose_turn_decision
from loopx.control_plane.turn_driver.loop_controller import (
    ScheduledTurnCheck,
    scheduled_turn_followups,
)


def _guard() -> dict[str, Any]:
    return compose_turn_decision(
        {
            "ok": True,
            "goal_id": "goal-alpha",
            "agent_id": "agent-alpha",
            "agent_identity": {
                "agent_id": "agent-alpha",
                "registered_agents": ["agent-alpha"],
            },
            "decision": "run",
            "should_run": True,
            "effective_action": "normal_run",
            "state": "eligible",
            "reason": "eligible for next turn",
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
                "execution_context": {
                    "valid": True,
                    "scheduler_owner": "outer_controller",
                },
            },
            "selected_todo": {
                "todo_id": "todo_sibling",
                "task_class": "advancement_task",
                "status": "open",
                "claimed_by": "agent-alpha",
                "text": "[P1] Advance untouched sibling.",
            },
            "interaction_contract": {
                "schema_version": "loopx_interaction_contract_v0",
                "mode": "normal_run",
                "agent_channel": {
                    "primary_action": "Advance untouched sibling todo_sibling.",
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


def _actor() -> dict[str, Any]:
    return {
        "goal_id": "goal-alpha",
        "agent_id": "agent-alpha",
        "session_id": "session-alpha",
    }


def _failed_choice_execution(
    *,
    result_kind: str = "host_failure",
    host_invoked: bool = True,
    selection_host_invoked: bool = True,
    selection_todo_id: str = "todo_failed",
    quota_spent: bool = False,
    spend_count: int = 0,
    error_code: str | None = None,
    host_failure: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "ok": False,
        "schema_version": "loopx_turn_execution_v0",
        "mode": "run_once",
        "dry_run": False,
        "replayed": False,
        "execution_mode": "isolated-headless",
        "status": "failed",
        "result_kind": result_kind,
        "resume_turn_key": "sha256:failed-choice-key",
        "quota_slot_spend_count": spend_count,
        "agent_selection": {
            "host_invoked": selection_host_invoked,
            "todo_id": selection_todo_id,
        },
        "effects": {
            "host_invoked": host_invoked,
            "state_written": host_invoked,
            "quota_spent": quota_spent,
            "scheduler_acknowledged": False,
        },
        "receipt": {
            "ok": True,
            "schema_version": "loopx_turn_receipt_validation_v0",
            "turn_key": "sha256:failed-choice-key",
            "lineage": {
                "goal_id": "goal-alpha",
                "agent_id": "agent-alpha",
                "todo_id": "todo_failed",
            },
            "settlement_effect_id": "goal-alpha:agent-alpha:todo_failed:turn-1",
            "result_kind": result_kind,
            "completed_phases": [] if result_kind == "host_failure" else ["host_execute", "typed_result"],
            "failed_phase": "host_execute" if result_kind == "host_failure" else "validation",
            "status": "failed",
            "commit_eligibility": {
                "writeback": False,
                "quota_spend": False,
                "scheduler_ack": False,
            },
        },
    }
    if error_code is not None:
        payload["error_code"] = error_code
    if host_failure is not None:
        payload["host_failure"] = host_failure
    return payload


def test_post_dispatch_failed_choice_excludes_only_proven_todo() -> None:
    results = scheduled_turn_followups(
        _guard(),
        [
            ScheduledTurnCheck(
                _failed_choice_execution(
                    result_kind="host_failure",
                    host_failure={"kind": "timeout", "attempt": 1},
                )
            ),
            ScheduledTurnCheck(_failed_choice_execution(result_kind="validation_failed")),
        ],
        actor=_actor(),
    )
    assert results == [
        {"exclude_todo_id": "todo_failed"},
        {"exclude_todo_id": "todo_failed"},
    ]


def test_pre_dispatch_or_writeback_or_mismatched_failed_choice_is_not_excluded() -> None:
    cases = [
        # Pre-dispatch failure stays eligible for bounded pre-commit retry.
        _failed_choice_execution(host_invoked=False, selection_host_invoked=False),
        # Read-only selection succeeded (both host_invoked flags true), but work launch was explicitly refused.
        _failed_choice_execution(
            error_code="current_turn_work_changed",
            host_failure={"kind": "contract_rejected", "attempt": 1},
        ),
        _failed_choice_execution(
            error_code="current_turn_selection_changed",
        ),
        _failed_choice_execution(
            error_code="goal_launch_not_allowed",
        ),
        _failed_choice_execution(
            host_failure={"kind": "contract_rejected", "attempt": 1},
        ),
        # writeback_failed has its own recovery replay path.
        _failed_choice_execution(result_kind="writeback_failed"),
        # Mismatched agent_selection vs receipt lineage must fail closed.
        _failed_choice_execution(selection_todo_id="todo_other"),
        # Spent quota must never be classified as an unspent failed choice.
        _failed_choice_execution(quota_spent=True, spend_count=1),
    ]
    results = scheduled_turn_followups(
        _guard(),
        [ScheduledTurnCheck(case) for case in cases],
        actor=_actor(),
    )
    assert results == [{}] * len(cases)
