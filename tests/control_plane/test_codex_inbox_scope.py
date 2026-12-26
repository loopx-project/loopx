"""Bound codex_app_ssh_goal threads can resolve inbox scope on their first guard."""
from datetime import timedelta
import json
import os
from pathlib import Path

import pytest

from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
from loopx.control_plane.runtime.time import now_utc, utc_isoformat
from loopx.control_plane.testing.canary_harness import write_fixture_registry
from loopx.thread_agent_binding import bind_thread_agent_in_registry
from tests.control_plane.canonical_authority_fixture import (
    initialize_canonical_authority, managed_module_sqlite_runtime,
    run_json_cli_inprocess,
)

GOAL = "goal-codex-inbox-scope"
TODO = "todo_codex_inbox_scope"
AGENT = "agent-codex-inbox"
THREAD = "thread-codex-inbox"


@pytest.fixture(scope="module", autouse=True)
def _module_sqlite_runtime(tmp_path_factory):
    with managed_module_sqlite_runtime(tmp_path_factory, "codex-inbox-scope-runtime"):
        yield


def _fixture(tmp_path: Path):
    runtime = tmp_path / "runtime"
    registry = tmp_path / "registry.json"
    state = tmp_path / "state.md"
    state.write_text(
        "---\nstatus: active\n---\n# Goal\n\n## Objective\n"
        "Deliver one validated synthetic change.\n\n## Next Action\n"
        "Run the selected Todo.\n",
        encoding="utf-8",
    )
    write_fixture_registry(
        project=tmp_path, runtime_root=runtime, registry_path=registry,
        goal_id=GOAL, domain="codex-inbox-scope",
        adapter_kind="generic_project_goal_v0", state_file=str(state),
        registered_agents=[AGENT, "agent-other"], quota_allowed_slots=None,
        extra_goal_fields={"coordination": {
            "registered_agents": [AGENT, "agent-other"], "handoff_mode": "hard_lease",
        }},
    )
    at = now_utc()
    lease = {
        "schema_version": "task_lease_v0", "goal_id": GOAL, "todo_id": TODO,
        "owner": AGENT, "idempotency_key": f"{AGENT}-execution",
        "write_scopes": [], "acquire_ttl_seconds": 600, "version": 2,
        "lease_epoch": 1, "status": "active",
        "acquired_at": utc_isoformat(at - timedelta(seconds=120)),
        "updated_at": utc_isoformat(at - timedelta(seconds=120)),
        "expires_at": utc_isoformat(at + timedelta(seconds=600)),
    }
    todo = {
        "schema_version": "todo_item_v0", "todo_id": TODO, "role": "agent",
        "source_section": "Agent Todo", "archive_state": "active",
        "text": "Deliver one validated synthetic change", "status": "open",
        "done": False, "task_class": "advancement_task", "priority": "P1",
        "claimed_by": AGENT, "index": 1,
    }
    projection = build_todo_runtime_shadow_projection(
        goal_id=GOAL, todos=[todo], leases=[lease], handoff_mode="hard_lease",
    )
    initialize_canonical_authority(
        runtime, GOAL, projection, state_path=state, provider="sqlite",
    )
    context_root = tmp_path / "context"
    context_root.mkdir(mode=0o700)
    capture_root = tmp_path / "captures"
    capture_root.mkdir()
    return runtime, registry, context_root, capture_root


def _begin_turn(tmp_path, runtime, registry, context_root, capture_root, monkeypatch):
    monkeypatch.setenv("CODEX_THREAD_ID", THREAD)
    code, payload = run_json_cli_inprocess(
        "quota", "should-run", "--goal-id", GOAL, "--agent-id", AGENT,
        "--runtime-profile", "codex_app_ssh_goal", "--begin-turn",
        "--todo-id", TODO, "--context-delivery", "auto",
        "--codex-context-root", str(context_root),
        "--decision-output-root", str(capture_root),
        registry_path=registry, runtime_root=runtime, cwd=tmp_path,
    )
    assert code == 0, payload
    return payload


def _native_scope(tmp_path, runtime, registry, context_root):
    from loopx.control_plane.turn_driver.codex_context import native_inbox_read_scope

    previous = os.getcwd()
    try:
        os.chdir(tmp_path)
        return native_inbox_read_scope(
            registry_path=registry, runtime_root=runtime, goal_id=GOAL,
            agent_id=AGENT, requested_turn_id=None, context_root=str(context_root),
        )
    finally:
        os.chdir(previous)


def test_bound_codex_app_ssh_turn_initializes_inbox_scope(tmp_path, monkeypatch):
    from loopx.control_plane.turn_driver.codex_context import read_context_capture_file

    runtime, registry, context_root, capture_root = _fixture(tmp_path)
    bound = bind_thread_agent_in_registry(
        registry_path=registry, goal_id=GOAL, host_surface="codex-app",
        thread_id=THREAD, agent_id=AGENT, execute=True,
    )
    assert bound["ok"] is True
    _begin_turn(tmp_path, runtime, registry, context_root, capture_root, monkeypatch)

    sessions = list(context_root.rglob("session.json"))
    assert len(sessions) == 1
    state = json.loads(sessions[0].read_text(encoding="utf-8"))
    assert state["session_id"] == THREAD
    assert state["cwd"] == str(tmp_path)
    recovery = state["recovery"]
    assert (recovery["goal_id"], recovery["agent_id"]) == (GOAL, AGENT)
    _, _, guard = read_context_capture_file(recovery["path"], recovery["sha256"], private=True)
    turn_id = guard["heartbeat_receipt"]["turn_instance_id"]

    scope = _native_scope(tmp_path, runtime, registry, context_root)
    assert scope is not None
    assert scope.turn_instance_id == turn_id


@pytest.mark.parametrize("bound_agent", [None, "agent-other"])
def test_codex_app_ssh_turn_does_not_seed_unmatched_thread(tmp_path, monkeypatch, bound_agent):
    runtime, registry, context_root, capture_root = _fixture(tmp_path)
    if bound_agent is not None:
        bound = bind_thread_agent_in_registry(
            registry_path=registry, goal_id=GOAL, host_surface="codex-app",
            thread_id=THREAD, agent_id=bound_agent, execute=True,
        )
        assert bound["ok"] is True
    _begin_turn(tmp_path, runtime, registry, context_root, capture_root, monkeypatch)

    assert not list(context_root.rglob("session.json"))
    assert _native_scope(tmp_path, runtime, registry, context_root) is None
