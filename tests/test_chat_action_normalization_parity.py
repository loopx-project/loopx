"""Python-to-TypeScript parity regressions for Chat action normalization and freshness."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from loopx.chat import action_normalization, proposal_freshness
from loopx.chat.actions import ChatActionService
from loopx.control_plane.collaboration.action_store import ChatActionStore
from loopx.control_plane.coordination.local_authority import (
    LocalCoordinationAuthorityUnavailable,
)
from loopx.control_plane.runtime.time import utc_isoformat


def _python_monitor_digest(todo: dict[str, object]) -> str:
    payload: dict[str, object] = {}
    for field in proposal_freshness.MONITOR_SEMANTIC_CONFIG_FIELDS:
        value = todo.get(field)
        if field == "material_change_generation":
            if value is None or value == "":
                payload[field] = 0
            elif isinstance(value, bool):
                payload[field] = int(value)
            elif isinstance(value, int):
                payload[field] = value
            elif isinstance(value, str):
                stripped = value.strip()
                if not stripped:
                    payload[field] = 0
                else:
                    try:
                        payload[field] = int(stripped)
                    except ValueError:
                        payload[field] = stripped
            else:
                payload[field] = str(value)
        elif field == "done":
            payload[field] = bool(value)
        elif field == "archive_state":
            payload[field] = str(value or "active").strip().lower()
        elif field == "watch_only":
            if isinstance(value, bool):
                payload[field] = value
            elif isinstance(value, str) and value.strip().lower() in {"true", "false"}:
                payload[field] = value.strip().lower() == "true"
            else:
                payload[field] = None
        elif field == "target_key":
            payload[field] = value.strip() or None if isinstance(value, str) else value
        else:
            payload[field] = value
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _make_service(tmp_path: Path) -> ChatActionService:
    project = tmp_path / "project"
    project.mkdir(parents=True)
    registry = project / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "goals": [
                    {
                        "id": "g1",
                        "repo": str(project),
                        "state_file": "ACTIVE_GOAL_STATE.md",
                        "coordination": {"registered_agents": ["a1"]},
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    return ChatActionService(
        store=ChatActionStore(tmp_path / "actions"),
        registry_path=registry,
    )


def test_p1_1_operation_payload_digest_matches_python_sort_keys_and_numbers(
    tmp_path: Path,
) -> None:
    service = _make_service(tmp_path)
    payload = {
        "10": "a",
        "2": "b",
        "0": "c",
        "-1": "d",
        "!": "e",
        "num": 1.0,
        "neg": -0.0,
        "sci": 1e-5,
        "big": 9007199254740993,
        "cjk": "中文",
    }
    digest = hashlib.sha256(
        json.dumps(
            payload,
            allow_nan=False,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    expires = utc_isoformat(datetime.now(timezone.utc) + timedelta(hours=2))
    normalized = service._normalize(
        "operation.execute",
        {
            "schema_version": "loopx_operation_request_v0",
            "goal_id": "g1",
            "agent_id": "a1",
            "domain": "demo",
            "operation_kind": "simulate",
            "operation_schema": "demo_v0",
            "payload_ref": "ref-1",
            "payload": payload,
            "payload_digest": digest,
            "projection": {
                "schema_version": "loopx_operation_projection_v0",
                "title": "Demo",
                "subtitle": "Sub",
                "focus": "Focus",
                "warning": "Warn",
                "simulated": True,
                "fields": [{"label": "K", "value": "V"}],
            },
            "destination_account_ref": "acct-1",
            "expires_at": expires,
            "authorized_principals": ["owner:alice"],
            "executor": {
                "extension_id": "ext",
                "protocol": "p0",
                "permission": "perm",
                "revision": "r1",
            },
        },
    )
    assert normalized["payload_digest"] == digest


def test_p1_2_malformed_inputs_never_run_host_locks_or_resolve_endpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _make_service(tmp_path)
    called = False

    def _boom(*args: object, **kwargs: object) -> str:
        nonlocal called
        called = True
        raise AssertionError("should not be called on malformed input")

    monkeypatch.setattr(service, "_resolve_goal_agent", _boom)
    with pytest.raises(ValueError, match="text must be bounded visible text"):
        service._normalize(
            "todo.create",
            {"goal_id": "g1", "text": "", "endpoint_id": "codex"},
        )
    assert not called

    from loopx.control_plane.collaboration import goal_instance_scope
    from loopx import thread_agent_binding

    monkeypatch.setattr(
        thread_agent_binding, "resolve_registry_thread_agent_binding", _boom
    )
    monkeypatch.setattr(goal_instance_scope, "collaboration_goal_scope", _boom)
    payload = {"ok": True}
    digest = hashlib.sha256(
        json.dumps(payload, allow_nan=False, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    with pytest.raises(ValueError, match="masquerade as simulation"):
        service._normalize(
            "operation.execute",
            {
                "schema_version": "loopx_operation_request_v0",
                "goal_id": "g1",
                "agent_id": "a1",
                "domain": "demo",
                "operation_kind": "exec",
                "operation_schema": "demo_v0",
                "payload_ref": "ref-1",
                "payload": payload,
                "payload_digest": digest,
                "projection": {
                    "schema_version": "loopx_operation_projection_v0",
                    "title": "Demo",
                    "subtitle": "Sub",
                    "focus": "Focus",
                    "warning": "Warn",
                    "simulated": True,
                    "fields": [{"label": "K", "value": "V"}],
                },
                "destination_account_ref": "acct-1",
                "expires_at": utc_isoformat(datetime.now(timezone.utc) + timedelta(hours=2)),
                "authorized_principals": ["owner:alice"],
                "executor": {
                    "kind": "agent_session",
                    "host_surface": "web",
                    "thread_id": "t-1",
                    "revision": "agent-session-handoff-v0",
                },
            },
        )
    assert not called

    def _unavailable(*args: object, **kwargs: object) -> dict[str, object]:
        raise LocalCoordinationAuthorityUnavailable(
            "store unavailable", code="store_unavailable", payload={"ok": False}
        )

    monkeypatch.setattr(service, "_goal", _unavailable)
    with pytest.raises(LocalCoordinationAuthorityUnavailable, match="store unavailable"):
        service._normalize("agent.bind", {"goal_id": "g1", "agent_id": "a1"})


def test_p1_3_freshness_empty_goal_id_falls_back_to_context_goal_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed_todo = {
        "text": "Monitor",
        "status": "done",
        "done": True,
        "archive_state": "active",
        "updated_at": "2026-12-26T01:00:00Z",
    }
    monkeypatch.setattr(
        proposal_freshness,
        "lookup_monitor_todo",
        lambda host, gid, tid, cache=None: closed_todo if (gid, tid) == ("g-1", "todo-1") else None,
    )
    host = SimpleNamespace(
        store=SimpleNamespace(
            list=lambda **kwargs: [
                {
                    "proposal_id": "p-empty",
                    "status": "preview_ready",
                    "action_kind": "monitor.update",
                    "created_at": "2026-12-25T23:00:00Z",
                    "context": {"goal_id": "g-1"},
                    "normalized_parameters": {"goal_id": "", "todo_id": "todo-1"},
                }
            ]
        )
    )
    projected = proposal_freshness.list_proposals_with_freshness(
        host,
        goal_id=None,
        context_kind=None,
        status=None,
        project_recovery=lambda p: p,
    )
    assert projected[0]["status"] == "stale"
    assert projected[0]["stale"]["superseded_by"] == "target_todo_closed"


def test_p1_4_integral_floats_rejected_and_monitor_digest_matches_python(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _make_service(tmp_path)
    with pytest.raises(ValueError, match="non-negative integer"):
        service._normalize(
            "todo.update",
            {
                "goal_id": "g1",
                "todo_id": "todo_1",
                "operation": "complete",
                "agent_id": "a1",
                "task_lease_idempotency_key": "k1",
                "task_lease_expected_version": 1.0,
            },
        )
    with pytest.raises(ValueError, match="positive token allowance"):
        service._normalize(
            "goal.create",
            {
                "goal_id": "new-goal",
                "title": "New",
                "agent_id": "codex",
                "native_token_budget": 100.0,
            },
        )
    with pytest.raises(ValueError, match="positive integer"):
        service._normalize(
            "pr.merge",
            {"repository": "org/repo", "pr_number": 42.0},
        )

    class _CustomObj:
        def __str__(self) -> str:
            return "custom-repr-value"

    todos = [
        {"material_change_generation": 2.0, "text": "中文", "expires_at": _CustomObj()},
        {"material_change_generation": -0.0, "priority": 1e-5},
        {"material_change_generation": 9007199254740993},
        {"material_change_generation": "99999999999999999999"},
        {"material_change_generation": "1_000"},
    ]
    for todo in todos:
        assert proposal_freshness.monitor_semantic_config_digest(todo) == _python_monitor_digest(todo)

    rpc_calls = 0

    def _no_rpc(*args: object, **kwargs: object) -> object:
        nonlocal rpc_calls
        rpc_calls += 1
        raise AssertionError("empty list must short-circuit before RPC")

    monkeypatch.setattr(proposal_freshness, "effect_runtime_result", _no_rpc)
    empty_host = SimpleNamespace(store=SimpleNamespace(list=lambda **kwargs: []))
    assert (
        proposal_freshness.list_proposals_with_freshness(
            empty_host,
            goal_id=None,
            context_kind=None,
            status=None,
            project_recovery=lambda p: p,
        )
        == []
    )
    assert rpc_calls == 0


def test_r2_p1_operation_omits_origin_goal_ref_when_scope_ref_is_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from contextlib import contextmanager
    from loopx.control_plane.collaboration import goal_instance_scope
    from loopx import thread_agent_binding

    service = _make_service(tmp_path)

    @contextmanager
    def _fake_scope(*args: object, **kwargs: object):
        yield SimpleNamespace(goal={"id": "g1", "status": "active"}, current_goal_ref=None)

    monkeypatch.setattr(
        thread_agent_binding,
        "resolve_registry_thread_agent_binding",
        lambda **kwargs: {"status": "bound", "goal_id": "g1", "agent_id": "a1"},
    )
    monkeypatch.setattr(goal_instance_scope, "collaboration_goal_scope", _fake_scope)

    payload = {"ok": True}
    digest = hashlib.sha256(
        json.dumps(payload, allow_nan=False, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    normalized = service._normalize(
        "operation.execute",
        {
            "schema_version": "loopx_operation_request_v0",
            "goal_id": "g1",
            "agent_id": "a1",
            "domain": "demo",
            "operation_kind": "exec",
            "operation_schema": "demo_v0",
            "payload_ref": "ref-1",
            "payload": payload,
            "payload_digest": digest,
            "projection": {
                "schema_version": "loopx_operation_projection_v0",
                "title": "Demo",
                "subtitle": "Sub",
                "focus": "Focus",
                "warning": "Warn",
                "simulated": False,
                "fields": [{"label": "K", "value": "V"}],
            },
            "destination_account_ref": "acct-1",
            "expires_at": utc_isoformat(datetime.now(timezone.utc) + timedelta(hours=2)),
            "authorized_principals": ["owner:alice"],
            "executor": {
                "kind": "agent_session",
                "host_surface": "web",
                "thread_id": "t-1",
                "revision": "agent-session-handoff-v0",
            },
        },
    )
    assert "origin_goal_ref" not in normalized
