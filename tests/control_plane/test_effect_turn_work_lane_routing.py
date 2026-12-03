from __future__ import annotations

from loopx.control_plane.effect_program import (
    interpret_quota_should_run_packet,
)
from loopx.control_plane.testing.quota_fixtures import (
    quota_status_payload,
    quota_todo_item,
)
from loopx.quota import build_quota_should_run

GOAL_ID = "effect-interpreter-fixture"


def test_due_monitor_run_routes_through_effect_turn() -> None:
    items = [
        quota_todo_item(
            todo_id="todo_monitor_route",
            text="[P2] Watch the target",
            task_class="continuous_monitor",
            action_kind="watch",
            next_due_at="2026-08-08T00:00:00+00:00",
            target_key="route-target",
        )
    ]
    payload = quota_status_payload(
        goal_id=GOAL_ID,
        status="active",
        agent_todo_items=items,
        recommended_action="Watch the target",
        next_action="Watch the target",
    )
    packet = build_quota_should_run(payload, goal_id=GOAL_ID)
    turn = interpret_quota_should_run_packet(
        packet,
        goal_id=GOAL_ID,
        agent_id="codex-fixture",
    )

    assert turn.interpretation.route == "continuous_monitor"
    assert turn.interpretation.obligation == "attempt_due_monitor"
    assert turn.observation.decision == "run"
    assert turn.observation.effective_action == "normal_run"
    assert turn.next_effect.cli_actions


def test_create_canonical_todo_if_promoted_pins_request_runtime_revision(
    tmp_path, monkeypatch
) -> None:
    from contextlib import contextmanager

    from loopx.control_plane import effect_runtime
    from loopx.control_plane.todos import provider_create

    @contextmanager
    def _fake_registry_source(_path, **kwargs):
        yield {}

    revisions: list[object] = []
    source_authority = next(iter(provider_create.LOCAL_AUTHORITY_SOURCES))

    def _spy(method: str, params: dict, **kwargs):
        revisions.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        return {
            "status": "applied",
            "source_authority": source_authority,
            "decision_read_from_provider": True,
            "legacy_fallback_used": False,
            "changed": True,
            "todo_id": "todo_created1",
        }

    monkeypatch.setattr(provider_create, "authority_registry_source", _fake_registry_source)
    monkeypatch.setattr(
        provider_create, "registered_agent_ids_from_registry", lambda _p, _g: ["antigravity"]
    )
    monkeypatch.setattr(
        provider_create,
        "settle_canonical_todo_projection",
        lambda payload, **kwargs: payload,
    )
    monkeypatch.setattr(provider_create, "effect_runtime_result", _spy)
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    result = provider_create.create_canonical_todo_if_promoted(
        registry_path=tmp_path / "registry.json",
        runtime_root=tmp_path,
        goal_id=GOAL_ID,
        role="agent",
        text="Verify scope pinning",
        status="open",
        actor_agent_id="antigravity",
        claimed_by="antigravity",
        metadata={},
        dry_run=True,
    )
    assert result["todo_id"] == "todo_created1"
    assert len(revisions) == 1 and revisions[0] is not None
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
