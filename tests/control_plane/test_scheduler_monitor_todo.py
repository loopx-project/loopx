from __future__ import annotations

from loopx.control_plane.scheduler.monitor_todo import monitor_todo_missing_schedule
from loopx.control_plane.testing.quota_fixtures import quota_todo_summary


def test_watch_only_monitor_without_schedule_is_not_a_schedule_gap() -> None:
    monitor = {
        "status": "open",
        "task_class": "continuous_monitor",
        "watch_only": "true",
    }

    assert monitor_todo_missing_schedule(monitor) is False

    summary = quota_todo_summary([monitor])
    assert summary["monitor_schedule_gap_count"] == 0
    assert summary["monitor_schedule_gap_items"] == []


def test_actionable_monitor_without_schedule_remains_a_schedule_gap() -> None:
    monitor = {
        "status": "open",
        "task_class": "continuous_monitor",
    }

    assert monitor_todo_missing_schedule(monitor) is True


def test_monitor_batch_receipts_plan_pins_request_runtime_revision(monkeypatch) -> None:
    from loopx.control_plane import effect_runtime
    from loopx.control_plane.scheduler import monitor_batch_receipts

    revisions: list[object] = []

    def _spy(method: str, params: dict, **kwargs):
        revisions.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        return {
            "schema_version": "loopx_monitor_batch_plan_result_v0",
            "writeback": {"ok": True},
        }

    monkeypatch.setattr(monitor_batch_receipts, "effect_runtime_result", _spy)
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    result = monitor_batch_receipts._plan(
        {"goal_id": "goal-1"}, registered_agents=[], todos=[]
    )
    assert result["writeback"] == {"ok": True}
    assert len(revisions) == 1 and revisions[0] is not None
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
