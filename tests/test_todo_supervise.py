"""End-to-end smoke for Core-owned `loopx todo supervise` CLI and Chat HTTP API."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from loopx.chat.server import ChatHTTPServer, ChatRequestHandler
from loopx.cli import main as cli_main
from loopx.control_plane import effect_runtime
from loopx.control_plane.coordination.local_authority import (
    LocalCoordinationAuthorityRejection,
    read_canonical_todos_if_promoted,
)
from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
from loopx.control_plane.todos.mutation_api import add_goal_todo, update_goal_todo
from tests.control_plane.canonical_authority_fixture import (
    advance_canonical_fixture_authority,
    isolate_sqlite_runtime,
    promoted_create_fixture,
)


def _http_json(url: str, *, method: str = "GET", body: dict | None = None, headers: dict[str, str] | None = None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def test_cli_and_chat_http_todo_supervise(tmp_path: Path, monkeypatch, capsys) -> None:
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    goal_id = "goal-a"
    registry, runtime, _state = promoted_create_fixture(
        tmp_path, provider="sqlite", handoff_mode="hard_lease", registered_agents=["agent-a", "agent-b"],
    )
    try:
        # F2 regression: user todos cannot carry required_decision_scopes.
        with pytest.raises(ValueError, match="required_decision_scopes is only valid for agent todos"):
            add_goal_todo(
                registry_path=registry,
                goal_id=goal_id,
                runtime_root_arg=str(runtime),
                role="user",
                text="Approve production rollout",
                task_class="user_action",
                required_decision_scopes=[{"kind": "production", "granularity": "goal", "scope_key": "g"}],
                agent_id="agent-a",
            )

        direct = add_goal_todo(
            registry_path=registry,
            goal_id=goal_id,
            runtime_root_arg=str(runtime),
            role="user",
            text="Close verified stale check",
            task_class="user_action",
            bound_agent="agent-a",
            agent_id="agent-a",
        )
        direct_id = direct["todo_id"]

        # F3 regression: neither bound agent nor non-bound registered agent may write
        # supervise_recommendation without a lease (lease-exempt bypass reverted).
        for actor in ("agent-a", "agent-b"):
            with pytest.raises(LocalCoordinationAuthorityRejection):
                update_goal_todo(
                    registry_path=registry,
                    goal_id=goal_id,
                    runtime_root_arg=str(runtime),
                    todo_id=direct_id,
                    role="user",
                    agent_id=actor,
                    supervise_recommendation={
                        "schema_version": "todo_supervise_recommendation_v0",
                        "action": "complete",
                        "reversible": True,
                        "summary": "Should not bypass lease",
                    },
                )

        # Seed the direct recommendation directly in the disposable canonical fixture via CAS
        # to exercise Core plan/execute without granting agent lease-exempt writes.
        projection = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id=goal_id)
        assert isinstance(projection, dict)
        updated_todos = []
        for row in projection["todos"]:
            if row.get("todo_id") == direct_id:
                updated_todos.append({
                    **row,
                    "supervise_recommendation": {
                        "schema_version": "todo_supervise_recommendation_v0",
                        "action": "complete",
                        "reversible": True,
                        "summary": "Verified obsolete in smoke",
                    },
                })
            else:
                updated_todos.append(row)
        advance_canonical_fixture_authority(
            runtime,
            goal_id,
            build_todo_runtime_shadow_projection(
                goal_id=goal_id,
                todos=updated_todos,
                handoff_mode="hard_lease",
            ),
            operation_id="seed-supervise-rec-smoke",
        )

        gate = add_goal_todo(
            registry_path=registry,
            goal_id=goal_id,
            runtime_root_arg=str(runtime),
            role="user",
            text="Approve production deploy",
            task_class="user_gate",
            agent_id="agent-a",
        )
        gate_id = gate["todo_id"]

        agent_wait = add_goal_todo(
            registry_path=registry,
            goal_id=goal_id,
            runtime_root_arg=str(runtime),
            role="agent",
            text="Follow-up after stale check",
            resume_when=f"todo_done:{direct_id}",
            status="blocked",
            agent_id="agent-a",
        )
        assert agent_wait["todo_id"]

        # CLI dry-run preview does not mutate state.
        rc = cli_main([
            "--registry", str(registry),
            "--runtime-root", str(runtime),
            "todo", "supervise",
            "--goal-id", goal_id,
            "--format", "json",
        ])
        assert rc == 0
        preview = json.loads(capsys.readouterr().out)
        assert preview["executed"] is False
        assert preview["plan"]["direct_resolve_ids"] == [direct_id]
        assert preview["plan"]["hard_gate_hold_ids"] == [gate_id]

        # Chat HTTP GET (read-only) & POST auth enforcement + owner execution.
        server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
        server.registry_path = registry
        server.runtime_root = runtime
        server.runtime_root_override = runtime
        server.verbose = False
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{port}/api/chat/goals/{goal_id}/todo-supervise"
            status, get_body = _http_json(base)
            assert status == 200
            assert get_body["plan"]["direct_resolve_ids"] == [direct_id]
            assert get_body["plan"]["hard_gate_hold_ids"] == [gate_id]

            # Missing owner header fails closed with 403.
            status, no_owner = _http_json(base, method="POST", body={})
            assert status == 403
            assert no_owner["error_code"] == "owner_required"

            # Explicit read_only fails closed with 403 even with owner header.
            status, ro = _http_json(base, method="POST", body={"read_only": True}, headers={"X-LoopX-Local-Owner": "1"})
            assert status == 403
            assert ro["error_code"] == "read_only"

            # Authorized owner POST with empty body (exact Workbench payload) executes ONLY direct_resolve_ids,
            # derives actor from bound_agent, reports unblocked agent todo, and never touches hard_gate_hold_ids.
            status, exec_body = _http_json(base, method="POST", body={}, headers={"X-LoopX-Local-Owner": "1"})
            assert status == 200, exec_body
            assert exec_body["ok"] is True
            assert exec_body["completed_todo_ids"] == [direct_id]
            assert exec_body["unblocked_todo_ids"] == [agent_wait["todo_id"]]
            assert gate_id in exec_body["hard_gate_hold_ids"]
            assert direct_id not in exec_body["hard_gate_hold_ids"]
        finally:
            server.shutdown()
            server.server_close()
    finally:
        scoped_dir = effect_runtime._runtime_dir()
        if any(scoped_dir.glob("runtime-*.json")):
            effect_runtime.restart_effect_runtime(wait_for_exit=True)
        effect_runtime.close_stale_cleanup_sweeps(runtime_dir=scoped_dir)


@pytest.mark.parametrize(
    "action_kind",
    [
        "merge_pr",
        "publish_release",
        "release_tag",
        "deploy_prod",
        "send_message",
        "delete_data",
    ],
)
def test_user_gate_holds_irreversible_action_kinds_even_with_user_action_class(action_kind: str) -> None:
    from loopx.control_plane.todos.user_gate import is_user_gate_todo_item

    item = {
        "todo_id": f"todo_{action_kind}",
        "role": "user",
        "status": "open",
        "task_class": "user_action",
        "action_kind": action_kind,
        "supervise_recommendation": {
            "schema_version": "todo_supervise_recommendation_v0",
            "action": "complete",
            "reversible": True,
            "summary": "Must still be held",
        },
    }
    assert is_user_gate_todo_item(item) is True
    plan = effect_runtime.effect_runtime_result(
        "todo.supervise.plan",
        {"goal_id": "goal-gate-check", "todos": [item]},
    )
    assert plan["hard_gate_hold_ids"] == [item["todo_id"]]
    assert plan["direct_resolve_ids"] == []
    assert plan["agent_supervise_ids"] == []


def test_user_gate_preserves_benign_user_actions_and_holds_explicit_user_gate() -> None:
    from loopx.control_plane.todos.user_gate import is_user_gate_todo_item

    assert is_user_gate_todo_item({"task_class": "user_action", "action_kind": "reminder"}) is False
    assert is_user_gate_todo_item({"task_class": "user_action", "action_kind": "review_periodic_report"}) is False
    assert is_user_gate_todo_item({"task_class": " USER_GATE ", "action_kind": "reminder"}) is True


def test_plan_goal_todo_supervise_preserves_truncated_source_totals(tmp_path: Path, monkeypatch) -> None:
    from loopx.control_plane.todos import supervise as supervise_mod

    capped_user_items = [
        {
            "todo_id": f"todo_u_{i}",
            "role": "user",
            "status": "open",
            "title": f"User item {i}",
            "task_class": "user_action",
        }
        for i in range(500)
    ]
    fake_snapshot = {
        "todos": capped_user_items,
        "user_todos": {
            "total_count": 535,
            "open_count": 518,
            "deferred_count": 2,
            "done_count": 17,
            "items": capped_user_items,
            "payload_compaction": {
                "compacted_lanes": {
                    "items": {"shown": 500, "total": 535},
                },
            },
        },
        "agent_todos": {"items": []},
    }
    monkeypatch.setattr(
        supervise_mod,
        "resolve_todo_read_source",
        lambda **_kwargs: ({"agents": ["agent-a"]}, None, tmp_path / "state.md", tmp_path, tmp_path / "reg.json"),
    )
    monkeypatch.setattr(supervise_mod, "read_canonical_todos_if_promoted", lambda **_kwargs: None)
    monkeypatch.setattr(supervise_mod, "list_goal_todos", lambda **_kwargs: fake_snapshot)

    result = supervise_mod.plan_goal_todo_supervise(
        registry_path=tmp_path / "reg.json",
        goal_id="goal-paged",
        runtime_root_arg=str(tmp_path),
    )
    plan = result["plan"]
    assert len(plan["items"]) == 500
    assert plan["open_count"] == 520
    assert plan["total"] == 535
    assert plan["truncated"] is True
