"""Tests for smart Antigravity default Steward executor selection."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from loopx.chat.session_open import open_chat_session
from loopx.chat_manager import (
    MANAGER_ALLOCATION_REASON_CONFIGURED_PREFERENCE,
    MANAGER_ALLOCATION_REASON_PINNED,
    MANAGER_ALLOCATION_REASON_PRODUCT_DEFAULT,
    MANAGER_ALLOCATION_REASON_SERVICE_OVERRIDE,
    MANAGER_ALLOCATION_REASON_USER_EXPLICIT,
    MANAGER_ENDPOINT_SOURCE_EXPLICIT_CONFIG,
    MANAGER_ENDPOINT_SOURCE_MACHINE_CONFIGURATION,
    MANAGER_ENDPOINT_SOURCE_PRODUCT_DEFAULT,
    manager_capabilities_projection,
    manager_executor_allocation,
)


def _controller(
    capabilities: list[dict[str, Any]],
    *,
    defaults: dict[str, Any] | None = None,
) -> Any:
    opened: list[dict[str, Any]] = []

    class _FakeController:
        def __init__(self) -> None:
            self.opened = opened
            self.store = None
            self.project_contexts = None
            self.steward_defaults = defaults or {}

        def capabilities(self) -> list[dict[str, Any]]:
            return list(capabilities)

        def open_session(self, **kwargs: Any) -> tuple[dict[str, Any], bool]:
            opened.append(dict(kwargs))
            return {
                "session_id": f"sess-{kwargs['agent_id']}",
                "agent_id": kwargs["agent_id"],
                "manager_executor_allocation": kwargs.get("manager_executor_allocation"),
            }, False

    return _FakeController()


def test_antigravity_container_without_codex_defaults_to_antigravity() -> None:
    caps = [
        {"agent_id": "codex", "available": False, "unavailable_reason": "executable_not_found"},
        {"agent_id": "antigravity", "available": True},
    ]
    ctrl = _controller(caps)
    alloc = manager_executor_allocation(
        ctrl,
        machine_defaults={},
        environ={},
        endpoint_capabilities=caps,
        host_container="antigravity",
    )
    assert alloc["executor_endpoint"] == "antigravity"
    assert alloc["executor_endpoint_source"] == MANAGER_ENDPOINT_SOURCE_PRODUCT_DEFAULT
    assert alloc["allocation_reason"] == MANAGER_ALLOCATION_REASON_PRODUCT_DEFAULT
    assert alloc["available"] is True
    assert alloc["model"] == "gemini-4-argon-high"


def test_antigravity_container_prefers_ready_antigravity_over_default_codex_when_unconfigured() -> None:
    caps = [
        {"agent_id": "codex", "available": True},
        {"agent_id": "antigravity", "available": True},
    ]
    ctrl = _controller(caps)
    alloc = manager_executor_allocation(
        ctrl,
        machine_defaults={},
        environ={},
        endpoint_capabilities=caps,
        host_container="antigravity",
    )
    assert alloc["executor_endpoint"] == "antigravity"
    assert alloc["executor_endpoint_source"] == MANAGER_ENDPOINT_SOURCE_PRODUCT_DEFAULT
    assert alloc["available"] is True


def test_standalone_workbench_without_codex_falls_back_to_ready_antigravity() -> None:
    caps = [
        {"agent_id": "codex", "available": False, "unavailable_reason": "executable_not_found"},
        {"agent_id": "antigravity", "available": True},
    ]
    ctrl = _controller(caps)
    alloc = manager_executor_allocation(
        ctrl,
        machine_defaults={},
        environ={},
        endpoint_capabilities=caps,
        host_container=None,
    )
    assert alloc["executor_endpoint"] == "antigravity"
    assert alloc["executor_endpoint_source"] == MANAGER_ENDPOINT_SOURCE_PRODUCT_DEFAULT
    assert alloc["available"] is True
    assert alloc["model"] == "gemini-4-argon-high"


def test_standalone_workbench_with_codex_preserves_codex_default() -> None:
    caps = [
        {"agent_id": "codex", "available": True},
        {"agent_id": "antigravity", "available": True},
    ]
    ctrl = _controller(caps)
    alloc = manager_executor_allocation(
        ctrl,
        machine_defaults={},
        environ={},
        endpoint_capabilities=caps,
        host_container=None,
    )
    assert alloc["executor_endpoint"] == "codex"
    assert alloc["executor_endpoint_source"] == MANAGER_ENDPOINT_SOURCE_PRODUCT_DEFAULT
    assert alloc["available"] is True


def test_explicit_machine_config_or_user_pick_or_pinned_never_silently_overridden() -> None:
    caps = [
        {"agent_id": "codex", "available": False, "unavailable_reason": "executable_not_found"},
        {"agent_id": "antigravity", "available": True},
    ]
    ctrl = _controller(caps)

    # 1. Explicit machine configuration for codex stays on codex and reports unavailable.
    configured = manager_executor_allocation(
        ctrl,
        machine_defaults={"executor_endpoint": "codex", "selection_policy": "preferred"},
        environ={},
        endpoint_capabilities=caps,
        host_container="antigravity",
    )
    assert configured["executor_endpoint"] == "codex"
    assert configured["executor_endpoint_source"] == MANAGER_ENDPOINT_SOURCE_MACHINE_CONFIGURATION
    assert configured["allocation_reason"] == MANAGER_ALLOCATION_REASON_CONFIGURED_PREFERENCE
    assert configured["available"] is False

    # 2. Pinned machine configuration stays on codex.
    pinned = manager_executor_allocation(
        ctrl,
        machine_defaults={"executor_endpoint": "codex", "selection_policy": "pinned"},
        environ={},
        endpoint_capabilities=caps,
        host_container="antigravity",
    )
    assert pinned["executor_endpoint"] == "codex"
    assert pinned["allocation_reason"] == MANAGER_ALLOCATION_REASON_PINNED
    assert pinned["available"] is False

    # 3. Explicit environment override stays on codex.
    env_override = manager_executor_allocation(
        ctrl,
        machine_defaults={},
        environ={"LOOPX_MANAGER_ENDPOINT": "codex"},
        endpoint_capabilities=caps,
        host_container="antigravity",
    )
    assert env_override["executor_endpoint"] == "codex"
    assert env_override["executor_endpoint_source"] == MANAGER_ENDPOINT_SOURCE_EXPLICIT_CONFIG
    assert env_override["allocation_reason"] == MANAGER_ALLOCATION_REASON_SERVICE_OVERRIDE
    assert env_override["available"] is False

    # 4. Explicit requested endpoint stays on codex.
    explicit_pick = manager_executor_allocation(
        ctrl,
        requested_endpoint="codex",
        machine_defaults={},
        environ={},
        endpoint_capabilities=caps,
        host_container="antigravity",
    )
    assert explicit_pick["executor_endpoint"] == "codex"
    assert explicit_pick["allocation_reason"] == MANAGER_ALLOCATION_REASON_USER_EXPLICIT
    assert explicit_pick["available"] is False


def test_open_chat_session_and_capabilities_projection_use_host_container(tmp_path: Path, monkeypatch: Any) -> None:
    import loopx.chat_manager as chat_manager

    caps = [
        {"agent_id": "codex", "available": False, "unavailable_reason": "executable_not_found"},
        {"agent_id": "antigravity", "available": True},
    ]
    ctrl = _controller(caps)
    monkeypatch.setattr(chat_manager, "steward_machine_defaults", lambda _ctrl: {})
    monkeypatch.setattr(
        chat_manager,
        "operator_credential_resolution",
        lambda _ctrl: {"environ": {}, "source": "none"},
    )

    session, resumed = open_chat_session(
        controller=ctrl,
        context_kind="manager",
        goal_id="loopx-manager",
        work_dir=tmp_path,
        objective="manager",
        mode="resume_latest",
        host_container="antigravity",
    )
    assert resumed is False
    assert session["agent_id"] == "antigravity"
    assert ctrl.opened[0]["agent_id"] == "antigravity"
    assert ctrl.opened[0]["manager_executor_allocation"]["model"] == "gemini-4-argon-high"

    # Capabilities projection also reflects Antigravity + matching model when unconfigured.
    store = SimpleNamespace(sessions=lambda: [])
    monkeypatch.setattr(chat_manager, "manager_channel_session", lambda _store, **_kw: None)
    projection = manager_capabilities_projection(
        ctrl,
        store,
        endpoint_capabilities=caps,
        host_container="antigravity",
    )
    assert projection["channel_binding"]["executor_endpoint"] == "antigravity"
    assert projection["model"] == "gemini-4-argon-high"


def test_persisted_codex_session_keeps_consistent_model_in_capabilities_under_agy_hint(
    tmp_path: Path, monkeypatch: Any
) -> None:
    import loopx.chat_manager as chat_manager
    from loopx.chat_store import ChatSessionStore

    caps = [
        {"agent_id": "codex", "available": True},
        {"agent_id": "antigravity", "available": True},
    ]
    ctrl = _controller(caps)
    monkeypatch.setattr(chat_manager, "steward_machine_defaults", lambda _ctrl: {})
    monkeypatch.setattr(
        chat_manager,
        "operator_credential_resolution",
        lambda _ctrl: {"environ": {}, "source": "none"},
    )

    store = ChatSessionStore(tmp_path / "sessions")
    persisted_alloc = manager_executor_allocation(
        ctrl,
        machine_defaults={},
        environ={},
        endpoint_capabilities=caps,
        host_container=None,
    )
    assert persisted_alloc["executor_endpoint"] == "codex"
    store.create_session(
        session_id="mgr-existing-codex",
        goal_id="loopx-manager",
        channel_id="manager",
        agent_id="codex",
        adapter_kind="codex",
        upstream_thread_id="thread-existing-codex",
    )
    store.update_session(
        "mgr-existing-codex",
        manager_executor_allocation=persisted_alloc,
    )

    projection = manager_capabilities_projection(
        ctrl,
        store,
        endpoint_capabilities=caps,
        host_container="antigravity",
    )
    binding = projection["channel_binding"]
    assert binding["executor_endpoint"] == "codex"
    assert binding["executor_endpoint_source"] == "session_binding"
    assert projection["model"] == binding["model"] == "gpt-6.1-sol"
    assert projection["reasoning_effort"] == binding["reasoning_effort"]
