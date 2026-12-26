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


def test_soft_claim_sqlite_rejects_supervise_recommendation_write(tmp_path: Path, monkeypatch) -> None:
    from loopx.control_plane.todos import supervise as supervise_mod

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    goal_id = "goal-a"
    registry, runtime, _state = promoted_create_fixture(
        tmp_path, provider="sqlite", handoff_mode="soft_claim", registered_agents=["agent-a", "agent-b"],
    )
    try:
        user_todo = add_goal_todo(
            registry_path=registry,
            goal_id=goal_id,
            runtime_root_arg=str(runtime),
            role="user",
            text="Check soft_claim supervise recommendation boundary",
            task_class="user_action",
            bound_agent="agent-a",
            agent_id="agent-a",
        )
        todo_id = user_todo["todo_id"]

        for actor in ("agent-a", "agent-b"):
            with pytest.raises(LocalCoordinationAuthorityRejection, match="does not own supervise_recommendation"):
                update_goal_todo(
                    registry_path=registry,
                    goal_id=goal_id,
                    runtime_root_arg=str(runtime),
                    todo_id=todo_id,
                    role="user",
                    agent_id=actor,
                    supervise_recommendation={
                        "schema_version": "todo_supervise_recommendation_v0",
                        "action": "complete",
                        "reversible": True,
                        "summary": "Must never persist under soft_claim",
                    },
                )

        preview = supervise_mod.plan_goal_todo_supervise(
            registry_path=registry,
            goal_id=goal_id,
            runtime_root_arg=str(runtime),
        )
        assert preview["plan"]["direct_resolve_ids"] == []
        assert preview["plan"]["agent_supervise_ids"] == [todo_id]
    finally:
        scoped_dir = effect_runtime._runtime_dir()
        if any(scoped_dir.glob("runtime-*.json")):
            effect_runtime.restart_effect_runtime(wait_for_exit=True)
        effect_runtime.close_stale_cleanup_sweeps(runtime_dir=scoped_dir)


@pytest.mark.parametrize(
    "action_kind",
    [
        "merge_pr",
        "merged_branch",
        "publish_release",
        "published",
        "release_tag",
        "released",
        "deploy_prod",
        "deployed",
        "send_message",
        "sent_email",
        "delete_data",
        "deleted_ref",
        "gated_work",
        "approved_change",
        "public_claim",
        "public-claim",
    ],
)
def test_supervise_holds_irreversible_action_kinds_without_polluting_user_gate_parity(action_kind: str) -> None:
    from loopx.control_plane.todos.user_gate import is_user_gate_todo_item

    item = {
        "todo_id": f"todo_{action_kind.replace('-', '_')}",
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
    # Shared user_gate.py stays in exact parity with quota_selection.ts / agent_scope_policy.ts:
    # explicit task_class="user_action" wins there.
    assert is_user_gate_todo_item(item) is False
    plan = effect_runtime.effect_runtime_result(
        "todo.supervise.plan",
        {"goal_id": "goal-gate-check", "todos": [item]},
    )
    assert plan["hard_gate_hold_ids"] == [item["todo_id"]]
    assert plan["direct_resolve_ids"] == []
    assert plan["agent_supervise_ids"] == []


@pytest.mark.parametrize(
    "action_kind",
    [
        "investigate",
        "delegate",
        "mitigate",
        "aggregate",
        "emerge",
        "ascend",
        "descend",
        "reminder",
        "review_periodic_report",
    ],
)
def test_supervise_does_not_false_positive_on_benign_action_kind_substrings(action_kind: str) -> None:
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
            "summary": "Safe reversible completion",
        },
    }
    assert is_user_gate_todo_item(item) is False
    plan = effect_runtime.effect_runtime_result(
        "todo.supervise.plan",
        {"goal_id": "goal-benign-check", "todos": [item]},
    )
    assert plan["hard_gate_hold_ids"] == []
    assert plan["direct_resolve_ids"] == [item["todo_id"]]


def test_user_gate_holds_explicit_user_gate_and_untyped_gate_hint() -> None:
    from loopx.control_plane.todos.user_gate import is_user_gate_todo_item

    assert is_user_gate_todo_item({"task_class": "user_gate", "action_kind": "reminder"}) is True
    assert is_user_gate_todo_item({"task_class": " USER_GATE ", "action_kind": "reminder"}) is True
    assert is_user_gate_todo_item({"action_kind": "credential_setup"}) is True
    assert is_user_gate_todo_item({"task_class": "user_action", "action_kind": "review_release"}) is False


def test_plan_goal_todo_supervise_fallback_preserves_safety_fields_and_active_counts(tmp_path: Path, monkeypatch) -> None:
    from loopx.control_plane.todos import supervise as supervise_mod

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    goal_id = "goal-a"
    registry, runtime, _state = promoted_create_fixture(
        tmp_path, provider="sqlite", handoff_mode="hard_lease", registered_agents=["agent-a"],
    )
    try:
        def _row(**fields):
            status = fields.get("status", "open")
            return {
                "schema_version": "todo_item_v0",
                "role": "user",
                "archive_state": "active",
                "source_section": "User Todo / Owner Review Reading Queue",
                "status": status,
                "done": status == "done",
                "task_class": "user_action",
                **fields,
            }

        todos: list[dict] = []
        for idx in range(505):
            todos.append(_row(
                todo_id=f"todo_done_{idx}",
                status="done",
                text=f"Completed item {idx}",
            ))
        for idx in range(45):
            todos.append(_row(
                todo_id=f"todo_open_{idx}",
                text=f"Open item {idx}",
            ))
        todos.extend([
            _row(
                todo_id="todo_malformed_rec",
                text="Check malformed fallback recommendation",
                supervise_recommendation={
                    "action": "complete",
                    "reversible": "yes",
                    "summary": "Leak /home/alice/secret.txt",
                },
            ),
            _row(
                todo_id="todo_scope_prod",
                text="Confirm production rollout scope",
                decision_scope={"kind": "production", "granularity": "goal", "scope_key": "prod"},
            ),
            _row(
                todo_id="todo_direct_rec",
                text="Close verified stale wording",
                supervise_recommendation={
                    "schema_version": "todo_supervise_recommendation_v0",
                    "action": "complete",
                    "reversible": True,
                    "summary": "Already verified",
                },
            ),
            _row(
                todo_id="todo_merge_action",
                text="Handle PR merge",
                action_kind="merge_pr",
                supervise_recommendation={
                    "schema_version": "todo_supervise_recommendation_v0",
                    "action": "complete",
                    "reversible": True,
                    "summary": "Must stay held",
                },
            ),
            _row(
                todo_id="todo_investigate_action",
                text="Investigate flaky log",
                action_kind="investigate",
                supervise_recommendation={
                    "schema_version": "todo_supervise_recommendation_v0",
                    "action": "complete",
                    "reversible": True,
                    "summary": "Reversible check complete",
                },
            ),
            _row(
                todo_id="todo_superseded_row",
                text="Replaced item",
                superseded_by="todo_open_0",
            ),
        ])
        advance_canonical_fixture_authority(
            runtime,
            goal_id,
            build_todo_runtime_shadow_projection(
                goal_id=goal_id,
                todos=todos,
                handoff_mode="hard_lease",
            ),
            operation_id="seed-fallback-safety-fields",
        )

        # Force the real list_goal_todos(..., limit=None, full_text=True, ...) fallback path
        # without mocking list_goal_todos itself.
        monkeypatch.setattr(supervise_mod, "read_canonical_todos_if_promoted", lambda **_kwargs: None)

        result = supervise_mod.plan_goal_todo_supervise(
            registry_path=registry,
            goal_id=goal_id,
            runtime_root_arg=str(runtime),
        )
        plan = result["plan"]
        assert plan["open_count"] == 50
        assert plan["total"] == 50
        assert plan["truncated"] is False
        assert len(plan["items"]) == 50
        assert "todo_scope_prod" in plan["hard_gate_hold_ids"]
        assert "todo_merge_action" in plan["hard_gate_hold_ids"]
        assert "todo_malformed_rec" in plan["hard_gate_hold_ids"]
        assert "todo_malformed_rec" not in plan["agent_supervise_ids"]
        assert "todo_malformed_rec" not in plan["direct_resolve_ids"]
        assert "/home/alice/secret.txt" not in json.dumps(plan)
        assert "todo_direct_rec" in plan["direct_resolve_ids"]
        assert "todo_investigate_action" in plan["direct_resolve_ids"]
        assert all(item["todo_id"] != "todo_superseded_row" for item in plan["items"])
    finally:
        scoped_dir = effect_runtime._runtime_dir()
        if any(scoped_dir.glob("runtime-*.json")):
            effect_runtime.restart_effect_runtime(wait_for_exit=True)
        effect_runtime.close_stale_cleanup_sweeps(runtime_dir=scoped_dir)
