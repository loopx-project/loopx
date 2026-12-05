"""Tests for unified managed Steward monitor visibility across Antigravity and Codex."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any

from loopx.capabilities.manager_context.inspection import manager_index
from loopx.capabilities.native_chat.steward_managed_mode import bound_steward_managed_monitors
from loopx.chat.coordination import prepare_turn_context
from loopx.chat_runtime import CodexAppServerAdapter


@dataclass
class _StubBindings:
    rows: list[dict[str, Any]]

    def read(self) -> dict[str, Any]:
        return {"schema_version": "loopx_chat_conversation_bindings_v0", "revision": 1, "bindings": self.rows}


class _StubStore:
    def __init__(self, root: Path, turn: dict[str, Any]) -> None:
        self.root = root
        self.turn = turn
        self.events: list[tuple[str, str, str, Any]] = []

    def load_turn(self, session_id: str, turn_id: str) -> dict[str, Any]:
        return self.turn

    def append_event(self, session_id: str, turn_id: str, *, kind: str, payload: Any) -> None:
        self.events.append((session_id, turn_id, kind, payload))


class _StubProjectContexts:
    def __init__(self, bindings: _StubBindings) -> None:
        self.conversation_bindings = bindings


class _StubController:
    def __init__(self, tmp_path: Path, bindings: _StubBindings, turn: dict[str, Any]) -> None:
        self.store = _StubStore(tmp_path / "chat", turn)
        self.store.root.mkdir(parents=True, exist_ok=True)
        self.registry_path = tmp_path / "registry.json"
        self.registry_path.write_text(json.dumps({"goals": []}), encoding="utf-8")
        self.coordination_runtime_root = tmp_path / "runtime"
        self.coordination_runtime_root.mkdir(parents=True, exist_ok=True)
        self.project_contexts = _StubProjectContexts(bindings)
        self.manager_scope_resolver = lambda _session: []
        self.closed = type("_Evt", (), {"is_set": staticmethod(lambda: False)})()

    def manager_runtime_profile(self, *_args, **_kwargs) -> dict[str, Any]:
        return {"runtime_profile": "restricted"}


class _StubCodexAdapter(CodexAppServerAdapter):
    def __init__(self) -> None:
        self.observation_only = False
        self.goal_driver = None
        self.session = type("_Sess", (), {
            "execution_mode": False,
            "read_only_review": False,
            "read_tool_handler": None,
            "team_plan_context": None,
        })()


class _StubGenericAdapter:
    observation_only = False
    team_plan_context = None


def _session(binding_id: str) -> dict[str, Any]:
    return {
        "session_id": "sess-1",
        "channel_id": "manager.external.steward-1",
        "goal_id": "loopx-manager",
        "agent_id": "codex",
        "upstream_mode": "default",
        "manager_authorization_scope_id": "scope-1",
        "steward_context": {
            "kind": "bound_steward",
            "audience": "bound_owner",
            "grant": "portfolio_read",
            "binding_id": binding_id,
            "source_ref": "a" * 24,
            "operator_ref": "b" * 24,
            "project_ref": "c" * 24,
            "workspace_path": "/authorized/project",
            "goal_ids": [],
        },
    }


def _patch_prepare_turn_context(monkeypatch, *, todos: list[dict[str, Any]], health: dict[str, Any]) -> None:
    import loopx.capabilities.manager_context as manager_ctx_pkg
    import loopx.capabilities.manager_context.execution as manager_exec
    import loopx.capabilities.native_chat.external_conversations as ext_conv
    import loopx.capabilities.native_chat.manager_context as native_ctx
    import loopx.capabilities.native_chat.steward_managed_mode as managed_mod
    import loopx.capabilities.native_chat.steward_monitor as monitor_mod
    import loopx.capabilities.steward_memory.runtime as memory_rt
    import loopx.chat.manager_context as ctx_mod

    monkeypatch.setattr(
        ctx_mod,
        "collect_manager_turn_context",
        lambda *_a, **_kw: {
            "schema_version": "manager_turn_context_v1",
            "scope": "external_goal_scope",
            "snapshot_id": "sha256:snap",
            "collection_completed_at": "2026-12-01T15:00:00Z",
            "coverage": {"discovered": 0, "verified": 0, "complete": True},
            "goals": [],
            "warnings": [],
            "authorization_scope_id": "scope-1",
            "bound_steward": {"authorized": True, "goal_count": 0, "empty": True},
        },
    )
    monkeypatch.setattr(
        ctx_mod,
        "manager_authorization_scope_is_current",
        lambda *_a, **_kw: True,
    )
    monkeypatch.setattr(
        ext_conv.ChatExternalConversations,
        "commission_evidence",
        lambda _self, _sess: [],
    )
    monkeypatch.setattr(
        ext_conv.ChatExternalConversations,
        "recovery_context",
        lambda _self, _sess, _turn: None,
    )
    monkeypatch.setattr(memory_rt, "recall_steward_memory_for_turn", lambda **_kw: None)
    monkeypatch.setattr(manager_ctx_pkg, "authority", lambda *_a, **_kw: {"targets": []})
    monkeypatch.setattr(manager_exec, "catalog", lambda *_a, **_kw: {"available": True, "bindings": []})
    monkeypatch.setattr(native_ctx, "native_manager_context", lambda ctx, *_a, **_kw: ctx)
    monkeypatch.setattr(managed_mod.StewardManagedMode, "health", lambda _self, _bid: health)
    monkeypatch.setattr(monitor_mod.StewardMonitor, "todos", lambda _self, _actor: todos)


def test_healthy_managed_steward_monitors_surface_on_codex_and_antigravity(tmp_path, monkeypatch):
    from loopx.capabilities.native_chat.steward_monitor import write_steward_monitor_scope

    binding_id = "bind1234"
    goal_id = f"steward-agent-{binding_id}"
    bindings = _StubBindings([
        {
            "binding_id": binding_id,
            "managed_actor": {
                "goal_id": goal_id,
                "agent_id": "steward",
                "session_id": "sess-1",
            },
        }
    ])
    controller = _StubController(tmp_path, bindings, {"turn_id": "turn-1", "message": "report", "origin": "lark"})
    write_steward_monitor_scope(
        controller.coordination_runtime_root,
        goal_id,
        "steward-gpt-mergeable-pr-monitor",
        {
            "schema_version": "steward_signal_monitor_scope_v0",
            "include_portfolio": False,
            "include_inbox": False,
            "pr_filter": {
                "exclude_drafts": True,
                "exclude_conflicting": True,
                "effective_verdicts": ["APPROVE"],
                "required_approver_declarations": ["gpt", "openai"],
            },
        },
    )
    todos = [
        {
            "todo_id": "todo_done",
            "task_class": "continuous_monitor",
            "status": "done",
            "target_key": "done-watch",
            "title": "Done monitor",
        },
        {
            "todo_id": "todo_pr_gpt",
            "task_class": "continuous_monitor",
            "status": "open",
            "cadence": "2h",
            "last_checked_at": "2026-12-01T07:12:59+08:00",
            "next_due_at": "2026-12-01T01:12:59Z",
            "target_key": "steward-gpt-mergeable-pr-monitor",
            "title": f"Monitor {controller.coordination_runtime_root}/secret for exact-head GPT APPROVE PRs",
        },
        {
            "todo_id": "todo_followup",
            "task_class": "advancement_task",
            "status": "open",
            "target_key": "steward-monitor-followup:todo_pr_gpt",
            "unblocks_todo_id": "todo_pr_gpt",
            "title": "Follow up GPT mergeable PR changes",
        },
    ]
    _patch_prepare_turn_context(
        monkeypatch,
        todos=todos,
        health={"available": True, "prepared": True, "goal_active": True, "scheduling_enabled": True},
    )

    session = _session(binding_id)
    scope = {"kind": "external_audience", "private_conversation": False, "bound_steward": True, "goal_ids": []}
    events: list[tuple[str, Any]] = []

    _, ag_context = prepare_turn_context(
        controller,
        _StubGenericAdapter(),
        session,
        "turn-1",
        lambda kind, payload: events.append((kind, payload)),
        scope=scope,
    )
    managed = ag_context["bound_steward"]["managed_steward"]
    assert managed["available"] is True
    assert managed["goal_id"] == goal_id
    assert managed["scheduling_enabled"] is True
    assert [row["todo_id"] for row in managed["monitors"]] == ["todo_pr_gpt", "todo_followup"]
    gpt_row = managed["monitors"][0]
    assert str(controller.coordination_runtime_root) not in gpt_row["title"]
    assert gpt_row["signal_scope"]["pr_filter"]["required_approver_declarations"] == ["gpt", "openai"]

    _, codex_context = prepare_turn_context(
        controller,
        _StubCodexAdapter(),
        session,
        "turn-1",
        lambda kind, payload: events.append((kind, payload)),
        scope=scope,
    )
    assert codex_context["bound_steward"]["managed_steward"] == managed
    assert manager_index(ag_context)["bound_steward"]["managed_steward"] == managed


def test_degraded_and_unprepared_bound_steward_preserve_parity(tmp_path, monkeypatch):
    binding_id = "bind9999"
    degraded_bindings = _StubBindings([
        {
            "binding_id": binding_id,
            "managed_actor": {
                "goal_id": f"steward-agent-{binding_id}",
                "agent_id": "steward",
                "session_id": "sess-1",
            },
        }
    ])
    controller = _StubController(tmp_path, degraded_bindings, {"turn_id": "turn-1", "message": "status", "origin": "lark"})
    _patch_prepare_turn_context(
        monkeypatch,
        todos=[],
        health={"available": False, "error_code": "managed_steward_identity_unavailable"},
    )
    session = _session(binding_id)
    scope = {"kind": "external_audience", "private_conversation": False, "bound_steward": True, "goal_ids": []}
    _, codex_context = prepare_turn_context(
        controller,
        _StubCodexAdapter(),
        session,
        "turn-1",
        lambda *_a: None,
        scope=scope,
    )
    assert codex_context["bound_steward"]["managed_steward"] == {
        "available": False,
        "goal_id": f"steward-agent-{binding_id}",
        "agent_id": "steward",
        "error_code": "managed_steward_identity_unavailable",
        "monitors": [],
    }
    assert manager_index(codex_context)["bound_steward"]["managed_steward"]["error_code"] == (
        "managed_steward_identity_unavailable"
    )

    # Feature-off parity when binding has no managed_actor.
    unprepared = _StubController(tmp_path, _StubBindings([{"binding_id": binding_id}]), {"turn_id": "turn-1", "message": "status", "origin": "lark"})
    assert bound_steward_managed_monitors(unprepared, session) is None
    _, plain_context = prepare_turn_context(
        unprepared,
        _StubCodexAdapter(),
        session,
        "turn-1",
        lambda *_a: None,
        scope=scope,
    )
    assert "managed_steward" not in dict(
        next(payload for _sid, _tid, kind, payload in unprepared.store.events if kind == "manager.context")["bound_steward"]
    )
    assert "bound_steward" not in plain_context
    assert plain_context == manager_index(
        next(payload for _sid, _tid, kind, payload in unprepared.store.events if kind == "manager.context"),
        status_on_demand=True,
    )
