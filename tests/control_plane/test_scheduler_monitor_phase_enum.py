from __future__ import annotations

from loopx.control_plane.scheduler.scheduler_hint import (
    MONITOR_WAIT_PHASE_RANK,
    MonitorWaitPhase,
)


def test_monitor_phase_enum_preserves_serialized_string_values() -> None:
    assert MonitorWaitPhase.EXPIRED == "expired"
    assert MonitorWaitPhase.ACTIVE_WINDOW == "active_window"
    assert MonitorWaitPhase.NEAR_WINDOW == "near_window"
    assert MonitorWaitPhase.FAR_WINDOW == "far_window"
    assert MonitorWaitPhase.CADENCE_ONLY == "cadence_only"
    assert all(isinstance(phase, str) for phase in MonitorWaitPhase)


def test_monitor_phase_rank_uses_serialized_values() -> None:
    assert MONITOR_WAIT_PHASE_RANK == {
        "active_window": 0,
        "near_window": 1,
        "cadence_only": 2,
        "far_window": 3,
    }


def test_poll_canonical_monitor_if_promoted_pins_request_runtime_revision(
    tmp_path, monkeypatch
) -> None:
    from contextlib import contextmanager

    from loopx.control_plane import effect_runtime
    from loopx.control_plane.scheduler import provider_monitor_poll

    @contextmanager
    def _fake_registry_source(_path):
        yield {}

    revisions: list[object] = []
    source_authority = next(iter(provider_monitor_poll.LOCAL_AUTHORITY_SOURCES))

    def _spy(method: str, params: dict, **kwargs):
        revisions.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        return {
            "status": "applied",
            "source_authority": source_authority,
            "decision_read_from_provider": True,
            "legacy_fallback_used": False,
            "writeback": {"ok": True},
            "provider_revision": "sqlite:rev:1",
        }

    monkeypatch.setattr(provider_monitor_poll, "authority_registry_source", _fake_registry_source)
    monkeypatch.setattr(
        provider_monitor_poll, "registered_agent_ids_from_registry", lambda _p, _g: ["agent-1"]
    )
    monkeypatch.setattr(
        provider_monitor_poll,
        "settle_canonical_todo_projection",
        lambda **kwargs: {"projection_delivery": "current", "projection_outbox": None},
    )
    monkeypatch.setattr(provider_monitor_poll, "effect_runtime_result", _spy)
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    result = provider_monitor_poll.poll_canonical_monitor_if_promoted(
        registry_path=tmp_path / "registry.json",
        runtime_root=tmp_path,
        goal_id="goal-1",
        execute=False,
        monitor_effect_id="mon-1",
        agent_id="agent-1",
        observation={"ok": True},
        intent={"action": "poll"},
    )
    assert result["ok"] is True
    assert len(revisions) == 1 and revisions[0] is not None
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
