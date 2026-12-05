from __future__ import annotations

from loopx.control_plane.quota.decision_summary import quota_plan_items


def test_quota_plan_items_flattens_state_groups() -> None:
    plan = {
        "groups": {
            "run": [],
            "waiting": [
                {"goal_id": "goal-a"},
                {"goal_id": "goal-b"},
            ],
            "unknown": [{"goal_id": "goal-c"}],
        }
    }

    assert quota_plan_items(plan) == [
        {"goal_id": "goal-a"},
        {"goal_id": "goal-b"},
        {"goal_id": "goal-c"},
    ]


def test_quota_plan_items_ignores_non_mapping_groups() -> None:
    assert quota_plan_items(
        {"groups": {"run": "not-a-list", "waiting": [{"goal_id": "goal-a"}]}}
    ) == [{"goal_id": "goal-a"}]


def test_normalize_work_yardstick_capture_pins_request_runtime_revision(monkeypatch) -> None:
    from loopx.control_plane import effect_runtime
    from loopx.control_plane.work_items import yardstick_decision

    revisions: list[object] = []
    yardstick_decision._capture.cache_clear()

    def _spy(method: str, params: dict, **kwargs):
        revisions.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        return {"metric": "ok"}

    monkeypatch.setattr(yardstick_decision, "effect_runtime_result", _spy)
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    try:
        result = yardstick_decision.normalize_work_yardstick_capture(
            {"metric": 1}, goal_id="goal-1", agent_id="agent-1", evidence_refs=[]
        )
    finally:
        yardstick_decision._capture.cache_clear()
    assert result == {"metric": "ok"}
    assert len(revisions) == 1 and revisions[0] is not None
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None


def test_project_work_yardstick_presentations_pins_request_runtime_revision(monkeypatch) -> None:
    from loopx.control_plane import effect_runtime
    from loopx.control_plane.work_items import yardstick_decision

    revisions: list[object] = []

    def _spy(method: str, params: dict, **kwargs):
        revisions.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        return {"captures": [{"metric": "ok"}], "comparisons": {}}

    monkeypatch.setattr(yardstick_decision, "effect_runtime_projection_result", _spy)
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    result = yardstick_decision.project_work_yardstick_presentations(
        [{"goal_id": "goal-1", "agent_id": "agent-1", "work_yardstick": {"metric": 1}}]
    )
    assert result == [
        {"goal_id": "goal-1", "agent_id": "agent-1", "work_yardstick": {"metric": "ok"}}
    ]
    assert len(revisions) == 1 and revisions[0] is not None
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
