"""Python transport contract tests for TypeScript-owned scheduler transition rules.

The authoritative cadence, host, backoff, and settled-replay contracts live in
`loopx/control_plane/scheduler/state_transition_rules.ts` and are covered directly
by `tests/control_plane_ts/scheduler_state_transition_rules.test.ts`.
`loopx/control_plane/scheduler/state_transition_rules.py` has been retired; this
suite guards the sole remaining Python transport caller in `monitor_todo.py`.
"""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from loopx.control_plane.effect_runtime import EffectRuntimeRejected
from loopx.control_plane.scheduler import monitor_todo
from loopx.control_plane.scheduler.monitor_todo import (
    MonitorScheduleProjection,
    SCHEDULER_STATE_TRANSITION_RESULT_SCHEMA,
    monitor_cadence_delta,
    monitor_next_due_at,
    project_monitor_todo_schedule,
)


def test_python_scheduler_state_transition_twin_is_retired() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    assert not (repo_root / "loopx/control_plane/scheduler/state_transition_rules.py").exists()
    assert (repo_root / "loopx/control_plane/scheduler/state_transition_rules.ts").is_file()


def test_monitor_schedule_projection_delegates_to_typescript_owner() -> None:
    cadence = project_monitor_todo_schedule(
        generated_at="2026-10-01T12:00:00Z",
        cadence="15m",
    )
    assert cadence == MonitorScheduleProjection(
        next_due_at="2026-10-01T12:15:00Z",
        schedule_source="cadence",
        cadence_seconds=900,
    )
    assert monitor_cadence_delta("15m") == timedelta(minutes=15)
    assert monitor_next_due_at(generated_at="2026-10-01T12:00:00Z", cadence="15m") == "2026-10-01T12:15:00Z"

    explicit = project_monitor_todo_schedule(
        generated_at="2026-10-01T12:00:00Z",
        cadence="15m",
        explicit_next_due_at="2026-10-01T13:30:00Z",
    )
    assert explicit == MonitorScheduleProjection(
        next_due_at="2026-10-01T13:30:00Z",
        schedule_source="explicit",
        cadence_seconds=900,
    )

    none_scheduled = project_monitor_todo_schedule(
        generated_at="2026-10-01T12:00:00Z",
        cadence=None,
    )
    assert none_scheduled == MonitorScheduleProjection(
        next_due_at=None,
        schedule_source="none",
        cadence_seconds=None,
    )


def test_monitor_schedule_projection_fails_closed_on_rejection_and_bad_shape(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _reject(_handler: str, _params: dict[str, object]) -> dict[str, object]:
        raise EffectRuntimeRejected("invalid monitor cadence")

    monkeypatch.setattr(monitor_todo, "effect_runtime_result", _reject)
    with pytest.raises(ValueError, match="invalid monitor cadence"):
        project_monitor_todo_schedule(generated_at="2026-10-01T12:00:00Z", cadence="bad")

    bad_payloads = [
        "not-a-mapping",
        {"schema_version": "wrong", "operation": "monitor_schedule"},
        {
            "schema_version": SCHEDULER_STATE_TRANSITION_RESULT_SCHEMA,
            "operation": "cadence",
            "next_due_at": None,
            "schedule_source": "none",
            "cadence_seconds": None,
        },
        {
            "schema_version": SCHEDULER_STATE_TRANSITION_RESULT_SCHEMA,
            "operation": "monitor_schedule",
            "next_due_at": None,
            "schedule_source": "invalid_source",
            "cadence_seconds": None,
        },
        {
            "schema_version": SCHEDULER_STATE_TRANSITION_RESULT_SCHEMA,
            "operation": "monitor_schedule",
            "next_due_at": None,
            "schedule_source": "cadence",
            "cadence_seconds": True,
        },
    ]
    for payload in bad_payloads:
        monkeypatch.setattr(monitor_todo, "effect_runtime_result", lambda _h, _p, out=payload: out)
        with pytest.raises(RuntimeError):
            project_monitor_todo_schedule(generated_at="2026-10-01T12:00:00Z", cadence="15m")
