from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from loopx.control_plane.scheduler import scheduler_hint as scheduler_hint_module
from loopx.control_plane.scheduler.arbitration import (
    SchedulerArbitration,
    SchedulerDisposition,
)
from loopx.control_plane.scheduler.state import (
    SCHEDULER_HOST_UPDATE_FAILURE_SCHEMA_VERSION,
)


CURRENT_TIME = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


COOLDOWN_TIMING_CASES = [
    {
        "id": "legacy_failure_does_not_silence_an_identified_gate",
        "elapsed_minutes": 1,
        "gate_id": "todo_new_gate",
        "notification_due": None,
    },
    {
        "id": "initial_failure_is_suppressed",
        "elapsed_minutes": 1,
        "notification_due": False,
    },
    {
        "id": "reminder_is_due_inside_the_next_host_window",
        "elapsed_minutes": 31,
        "notification_due": True,
    },
    {
        "id": "reminder_is_suppressed_after_the_host_window",
        "elapsed_minutes": 34,
        "notification_due": False,
    },
]


@pytest.mark.parametrize(
    "case",
    COOLDOWN_TIMING_CASES,
    ids=[case["id"] for case in COOLDOWN_TIMING_CASES],
)
def test_user_gate_notification_cooldown_timing(monkeypatch, case: dict) -> None:
    monkeypatch.setattr(scheduler_hint_module, "now_utc", lambda: CURRENT_TIME)
    failed_at = CURRENT_TIME - timedelta(minutes=case["elapsed_minutes"])

    hint = scheduler_hint_module.build_scheduler_hint(
        {"heartbeat_recommendation": {"recommended_mode": "human_gate"}, "gate_id": case.get("gate_id")},
        arbitration=SchedulerArbitration(
            SchedulerDisposition.HUMAN_GATE, "human_gate", "human_gate"
        ),
        scheduler_execution_context={
            "host_surface": "codex_app",
            "scheduler_owner": "host_automation",
            "execution_mode": "hosted_automation",
        },
        codex_app_current_rrule="FREQ=MINUTELY;INTERVAL=3",
        codex_app_scheduler_state={
            "host_update_failure": {
                "schema_version": SCHEDULER_HOST_UPDATE_FAILURE_SCHEMA_VERSION,
                "target_rrule": "FREQ=MINUTELY;INTERVAL=30",
                "observed_host_rrule": "FREQ=MINUTELY;INTERVAL=3",
                "failure_kind": "host_tool_failure",
                "failure_count": 1,
                "failed_at": failed_at.isoformat(),
            }
        },
    )
    cooldown = hint.get("user_gate_notification_cooldown")

    if case["notification_due"] is None:
        assert cooldown is None
        assert hint["app_automation"]["host_action"] == "none_recorded_host_failure"
        return
    assert cooldown is not None
    assert cooldown["cooldown_minutes"] == 30
    assert cooldown["reminder_window_minutes"] == 3
    assert cooldown["notification_due"] is case["notification_due"]
    assert cooldown["notification_suppressed"] is not case["notification_due"]


def test_scheduler_hint_prefers_complete_user_todo_gate_signature(monkeypatch) -> None:
    monkeypatch.setattr(scheduler_hint_module, "now_utc", lambda: CURRENT_TIME)
    failed_at = CURRENT_TIME - timedelta(minutes=1)
    truncated_lanes = {
        "gate_open_items": [{"todo_id": "gate_a"}, {"todo_id": "gate_b"}],
        "first_open_items": [
            {"todo_id": "gate_a", "task_class": "user_gate"},
            {"todo_id": "gate_b", "task_class": "user_gate"},
        ],
    }

    def _hint(signature: str | None, recorded_signature: str) -> dict:
        summary = {**truncated_lanes}
        if signature is not None:
            summary["notification_gate_signature"] = signature
        return scheduler_hint_module.build_scheduler_hint(
            {
                "heartbeat_recommendation": {"recommended_mode": "human_gate"},
                "user_todo_summary": summary,
            },
            arbitration=SchedulerArbitration(
                SchedulerDisposition.HUMAN_GATE, "human_gate", "human_gate"
            ),
            scheduler_execution_context={
                "host_surface": "codex_app",
                "scheduler_owner": "host_automation",
                "execution_mode": "hosted_automation",
            },
            codex_app_current_rrule="FREQ=MINUTELY;INTERVAL=3",
            codex_app_scheduler_state={
                "host_update_failure": {
                    "schema_version": SCHEDULER_HOST_UPDATE_FAILURE_SCHEMA_VERSION,
                    "target_rrule": "FREQ=MINUTELY;INTERVAL=30",
                    "observed_host_rrule": "FREQ=MINUTELY;INTERVAL=3",
                    "failure_kind": "host_tool_failure",
                    "failure_count": 1,
                    "failed_at": failed_at.isoformat(),
                    "notification_gate_signature": recorded_signature,
                }
            },
        )

    same = _hint("0123456789abcdef", "0123456789abcdef")
    assert same["user_gate_notification_cooldown"]["notification_suppressed"] is True
    assert same["app_automation"]["host_action"] == "none_recorded_host_failure"

    changed = _hint("fedcba9876543210", "0123456789abcdef")
    assert changed.get("user_gate_notification_cooldown") is None
    assert changed["app_automation"]["host_action"] == "none_recorded_host_failure"
