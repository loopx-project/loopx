"""Unit and integration tests for Steward delegation_filter and 3-preset standard catalog."""

from __future__ import annotations

from datetime import datetime, timezone
import http.client
import json
from pathlib import Path
import threading
from types import SimpleNamespace
from typing import Any

import pytest

from loopx.capabilities.native_chat import steward_monitor_signals
from loopx.capabilities.native_chat.steward_commands import native_command
from loopx.capabilities.native_chat.steward_monitor import (
    StewardMonitor,
    read_steward_monitor_scope,
    steward_monitor_snapshot_path,
    write_steward_monitor_scope,
)
from loopx.capabilities.native_chat.steward_monitor_config import (
    authorized_goals_for_steward_presets,
)
from loopx.capabilities.native_chat.steward_monitor_signals import collect_signal_monitor
from loopx.chat.server import ChatHTTPServer, ChatRequestHandler
from loopx.control_plane.effect_runtime import effect_runtime_result
from loopx.control_plane.todos.mutation_api import update_goal_todo
from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime
from tests.test_native_steward_private import steward as steward_fixture

steward = steward_fixture


def _fake_signal_controller(tmp_path: Path, registry_path: Path) -> Any:
    return SimpleNamespace(
        coordination_runtime_root=tmp_path,
        registry_path=registry_path,
        store=SimpleNamespace(load_session=lambda sid: {"session_id": sid, "channel_id": "manager"}),
        project_contexts=SimpleNamespace(
            conversation_bindings=SimpleNamespace(
                _core=lambda op, payload: effect_runtime_result(op, payload),
            )
        ),
    )


def test_collect_signal_monitor_delegation_filter_lifecycle_and_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime_root = tmp_path / "runtime"
    registry_path = tmp_path / "registry.json"
    registry_path.write_text(json.dumps({"goals": []}), encoding="utf-8")
    goal_id = "steward-agent-" + "a" * 24
    target_key = "steward-delegation-followthrough"
    write_steward_monitor_scope(
        runtime_root,
        goal_id,
        target_key,
        {
            "schema_version": "steward_signal_monitor_scope_v0",
            "include_portfolio": False,
            "include_inbox": False,
            "delegation_filter": {
                "lookback_hours": 72,
                "min_ack_stall_hours": 2,
                "min_progress_stall_hours": 6,
            },
        },
    )
    controller = _fake_signal_controller(runtime_root, registry_path)
    actor = {"goal_id": goal_id, "agent_id": "steward", "session_id": "session-1"}
    todo: dict[str, Any] = {
        "todo_id": "todo_delegation_1",
        "target_key": target_key,
        "priority": "P1",
        "text": "Track outgoing delegations",
        "result_hash": None,
    }

    current_time = {"value": datetime(2026, 12, 8, 11, 0, 0, tzinfo=timezone.utc)}
    current_rows: list[dict[str, Any]] = [
        {
            "request_id": "1" * 64,
            "goal_id": "alpha-goal",
            "agent_id": "worker-a",
            "delivery": {"status": "delivered", "at": "2026-12-08T10:00:00Z"},
            "read": {"status": "not_recorded", "at": None},
            "decision": {"status": "not_recorded", "at": None},
            "return_replies": [],
            "linked_todos": [],
            "warnings": [],
        }
    ]
    fail_tracking = {"raise": False}

    def fake_query(
        root: Any,
        reg: Any,
        *,
        goal_ids: Any,
        owner_scope: bool,
        channel_id: Any = None,
        offset: int = 0,
        limit: int = 12,
        **_kwargs: Any,
    ) -> dict[str, Any]:
        del root, reg
        assert channel_id == "manager" and _kwargs["source_session_id"] == "session-1"
        assert owner_scope is True
        assert goal_ids == ["alpha-goal"]
        if fail_tracking["raise"]:
            raise OSError("transient tracking store failure")
        page = current_rows[offset : offset + limit]
        return {
            "observed_at": current_time["value"].isoformat(),
            "rows": [dict(r, inbox_state=r.get("inbox_state", "delivered")) for r in page],
            "matched": len(current_rows),
            "coverage": {"scan_complete": True, "unreadable": 0},
        }

    monkeypatch.setattr(steward_monitor_signals, "now_utc", lambda: current_time["value"])
    monkeypatch.setattr("loopx.capabilities.manager_context.tracking.query", fake_query)
    # T+1h: healthy baseline -> no follow-up wakeup, snapshot written with 4 buckets.
    obs1, follow1 = collect_signal_monitor(
        controller,
        actor=actor,
        context={"goals": [{"goal_id": "alpha-goal", "attention": {"items": []}}]},
        todo=todo,
        session_scope_for_actor=lambda _a: ["alpha-goal", goal_id],
        read_todos=lambda _a: [],
        observe_github_prs=lambda _slug: {"status": "ok", "items": []},
    )
    assert obs1["material_change"] is False
    assert follow1 == []
    todo["result_hash"] = obs1["result_hash"]
    snap_path = steward_monitor_snapshot_path(runtime_root, goal_id, "todo_delegation_1")
    snap1 = json.loads(snap_path.read_text(encoding="utf-8"))
    assert snap1["delegation_summary"]["active_healthy_count"] == 1

    # T+1h45m: still <2h -> stable hash, 0 model calls.
    current_time["value"] = datetime(2026, 12, 8, 11, 45, 0, tzinfo=timezone.utc)
    obs2, follow2 = collect_signal_monitor(
        controller,
        actor=actor,
        context={"goals": [{"goal_id": "alpha-goal", "attention": {"items": []}}]},
        todo=todo,
        session_scope_for_actor=lambda _a: ["alpha-goal", goal_id],
        read_todos=lambda _a: [],
        observe_github_prs=lambda _slug: {"status": "ok", "items": []},
    )
    assert obs2["result_hash"] == obs1["result_hash"]
    assert obs2["material_change"] is False
    assert follow2 == []

    # Transient tracking error fails closed without overwriting snapshot.
    before_bytes = snap_path.read_bytes()
    fail_tracking["raise"] = True
    with pytest.raises(RuntimeError, match="temporarily unavailable"):
        collect_signal_monitor(
            controller,
            actor=actor,
            context={"goals": [{"goal_id": "alpha-goal", "attention": {"items": []}}]},
            todo=todo,
            session_scope_for_actor=lambda _a: ["alpha-goal", goal_id],
            read_todos=lambda _a: [],
            observe_github_prs=lambda _slug: {"status": "ok", "items": []},
        )
    assert snap_path.read_bytes() == before_bytes
    fail_tracking["raise"] = False

    # T+2h05m: crosses min_ack_stall_hours -> stalled_unacknowledged, triggers follow-up.
    current_time["value"] = datetime(2026, 12, 8, 12, 5, 0, tzinfo=timezone.utc)
    obs3, follow3 = collect_signal_monitor(
        controller,
        actor=actor,
        context={"goals": [{"goal_id": "alpha-goal", "attention": {"items": []}}]},
        todo=todo,
        session_scope_for_actor=lambda _a: ["alpha-goal", goal_id],
        read_todos=lambda _a: [],
        observe_github_prs=lambda _slug: {"status": "ok", "items": []},
    )
    assert obs3["material_change"] is True
    assert "--next-agent-todo" in follow3
    assert obs3["delegation_summary"]["stalled_unacknowledged_count"] == 1
    todo["result_hash"] = obs3["result_hash"]

    # Adopted + open Owner user_gate in context["goals"] stays active_healthy past 6h.
    current_rows[0]["decision"] = {"status": "adopt", "at": "2026-12-08T12:10:00Z"}
    current_rows[0]["inbox_state"] = "adopted"
    current_time["value"] = datetime(2026, 12, 8, 19, 30, 0, tzinfo=timezone.utc)
    obs4, _ = collect_signal_monitor(
        controller,
        actor=actor,
        context={
            "goals": [
                {
                    "goal_id": "alpha-goal",
                    "attention": {"items": [{"kind": "user_gate", "status": "open"}]},
                }
            ]
        },
        todo=todo,
        session_scope_for_actor=lambda _a: ["alpha-goal", goal_id],
        read_todos=lambda _a: [],
        observe_github_prs=lambda _slug: {"status": "ok", "items": []},
    )
    assert obs4["delegation_summary"]["stalled_in_flight_count"] == 0
    assert obs4["delegation_summary"]["active_healthy_count"] == 1
    assert obs4["delegation_buckets"]["active_healthy"][0]["waiting_on_owner_user_gate"] is True


def test_authorized_goals_for_steward_presets_derives_git_remotes_without_leaking_paths(
    tmp_path: Path,
) -> None:
    repo_dir = tmp_path / "repo-one"
    (repo_dir / ".git").mkdir(parents=True)
    (repo_dir / ".git" / "config").write_text(
        '[core]\n\trepositoryformatversion = 0\n[remote "origin"]\n\turl = git@github.com:acme/dynamic-repo.git\n',
        encoding="utf-8",
    )
    reg_path = tmp_path / "registry.json"
    reg_path.write_text(
        json.dumps(
            {
                "schema_version": "project_registry_v1",
                "goals": [
                    {
                        "id": "goal-git",
                        "status": "active",
                        "repo": str(repo_dir),
                        "github_authors": ["MaintainerA"],
                    },
                    {
                        "id": "goal-task-repo",
                        "status": "active",
                        "repo": str(tmp_path / "no-git"),
                        "task_repository": "git:github.com/acme/second-repo",
                    },
                    {
                        "id": "goal-stopped",
                        "status": "active",
                        "activation": {
                            "schema_version": "loopx_goal_activation_v1",
                            "state": "stopped",
                        },
                        "repo": str(repo_dir),
                        "github_repository": "acme/stopped-repo",
                    },
                    {
                        "id": "steward-agent-self",
                        "status": "active",
                        "github_repository": "acme/self-repo",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    controller = SimpleNamespace(
        registry_path=reg_path,
        project_contexts=SimpleNamespace(
            conversation_bindings=SimpleNamespace(
                steward_scope=lambda _sess: ["goal-git", "goal-task-repo", "goal-stopped", "steward-agent-self"]
            )
        ),
    )
    goals = authorized_goals_for_steward_presets(
        controller, session={"session_id": "s1"}, actor_goal_id="steward-agent-self"
    )
    by_id = {row["goal_id"]: row for row in goals}
    assert set(by_id) == {"goal-git", "goal-task-repo", "goal-stopped"}
    assert by_id["goal-git"]["github_repository"] == "acme/dynamic-repo"
    assert by_id["goal-git"]["github_authors"] == ["maintainera"]
    assert by_id["goal-task-repo"]["github_repository"] == "acme/second-repo"
    assert str(tmp_path) not in json.dumps(goals)


def test_http_steward_monitor_standard_presets_toggle_custom_isolation_and_legacy_compat(
    steward: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.test_native_steward_managed_mode import original, storage

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    store, runtime, _, transport, binding, _, _ = steward
    sid, managed = original(steward)
    storage(runtime, "sqlite")

    # Add one authorized active GitHub Goal so steward-stalled-pr-followthrough resolves dynamically.
    repo_dir = tmp_path / "authorized-github-goal"
    (repo_dir / ".git").mkdir(parents=True)
    (repo_dir / ".git" / "config").write_text(
        '[remote "origin"]\n\turl = https://github.com/acme/widget-service.git\n',
        encoding="utf-8",
    )
    reg = json.loads(runtime.registry_path.read_text(encoding="utf-8"))
    reg["goals"].append(
        {
            "id": "widget-goal",
            "status": "active",
            "repo": str(repo_dir),
            "coordination": {"registered_agents": ["worker"]},
        }
    )
    runtime.registry_path.write_text(json.dumps(reg), encoding="utf-8")

    prep_preview = managed.prepare(binding["binding_id"], session_id=sid)["plan"]
    actor = managed.prepare(
        binding["binding_id"],
        session_id=sid,
        expected_plan_id=prep_preview["plan_id"],
        execute=True,
    )["actor"]

    # Add a custom user incremental monitor that standard preset toggles must never touch.
    custom_added = native_command(
        runtime,
        [
            "todo",
            "add",
            "--goal-id",
            actor["goal_id"],
            "--role",
            "agent",
            "--execute",
            "--text",
            "Custom incremental watch",
            "--operation-id",
            "custom-incremental-op",
            "--task-class",
            "continuous_monitor",
            "--action-kind",
            "triage",
            "--continuation-policy",
            "same_agent_non_delivery",
            "--claimed-by",
            actor["agent_id"],
            "--target-key",
            "custom-incremental-watch",
            "--cadence",
            "60m",
            "--watch-only",
        ],
    )
    custom_todo_id = str(custom_added["todo_id"])

    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.chat_store, server.runtime_controller = store, runtime
    server.registry_path, server.runtime_root_override = runtime.registry_path, store.root.parent
    server.lark_private_conversations = transport
    server.lark_goal_topic_runtime = SimpleNamespace(health_snapshot=lambda: {}, close=lambda: None)
    server.verbose = False
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def request(path: str, body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
        conn = http.client.HTTPConnection(*server.server_address, timeout=20)
        try:
            conn.request(
                "GET" if body is None else "POST",
                path,
                None if body is None else json.dumps(body),
                headers={"Content-Type": "application/json"},
            )
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read())
        finally:
            conn.close()

    route = "/api/chat/lark/private-conversations/managed-steward/monitor"
    try:
        # 1. Enable all 3 standard presets via HTTP API.
        code, preview = request(
            route,
            {
                "binding_id": binding["binding_id"],
                "operation": "enable",
                "enable_standard_presets": True,
                "execute": False,
            },
        )
        assert code == 200 and preview["applied"] is False
        assert [p["preset_id"] for p in preview["plan"]["presets"]] == [
            "steward-portfolio-watch",
            "steward-delegation-followthrough",
            "steward-stalled-pr-followthrough",
        ]
        assert preview["plan"]["presets"][2]["dynamic_repositories"] == ["acme/widget-service"]

        code, applied = request(
            route,
            {
                "binding_id": binding["binding_id"],
                "operation": "enable",
                "enable_standard_presets": True,
                "plan_id": preview["plan"]["plan_id"],
                "execute": True,
            },
        )
        assert code == 200 and applied["applied"] is True
        assert applied["monitor"]["target_key"] == "steward-portfolio-watch"
        assert [p["enabled"] for p in applied["presets"]] == [True, False, True]
        assert read_steward_monitor_scope(
            runtime.coordination_runtime_root, actor["goal_id"], "steward-delegation-followthrough"
        ) is None
        opt_in = {
            "binding_id": binding["binding_id"],
            "operation": "enable",
            "presets": [{"preset_id": "steward-delegation-followthrough", "enabled": True}],
        }
        code, preview = request(route, {**opt_in, "execute": False})
        assert code == 200
        code, applied = request(route, {**opt_in, "plan_id": preview["plan"]["plan_id"], "execute": True})
        assert code == 200 and applied["applied"] is True
        assert [p["enabled"] for p in applied["presets"]] == [True, True, True]
        assert [p["cadence_minutes"] for p in applied["presets"]] == [120, 120, 1440]

        # Verify persisted signal scopes for delegation & dynamic stalled-PR presets.
        deleg_scope = read_steward_monitor_scope(
            runtime.coordination_runtime_root,
            actor["goal_id"],
            "steward-delegation-followthrough",
        )
        assert deleg_scope is not None
        assert deleg_scope["include_portfolio"] is False
        assert deleg_scope["delegation_filter"]["lookback_hours"] == 72
        assert deleg_scope["delegation_filter"]["min_ack_stall_hours"] == 4
        assert deleg_scope["delegation_filter"]["min_progress_stall_hours"] == 12

        pr_scope = read_steward_monitor_scope(
            runtime.coordination_runtime_root,
            actor["goal_id"],
            "steward-stalled-pr-followthrough",
        )
        assert pr_scope is not None
        assert pr_scope["repositories"] == ["acme/widget-service"]
        assert pr_scope["pr_filter"]["min_stalled_hours"] == 12

        # Verify slowing stalled-PR preset beyond 24h (e.g. 48h = 2880m) works cleanly.
        slow_req = {
            "binding_id": binding["binding_id"],
            "operation": "enable",
            "presets": [
                {
                    "preset_id": "steward-stalled-pr-followthrough",
                    "enabled": True,
                    "cadence_minutes": 2880,
                }
            ],
        }
        code, slow_prev = request(route, {**slow_req, "execute": False})
        assert code == 200
        code, slow_applied = request(
            route,
            {**slow_req, "plan_id": slow_prev["plan"]["plan_id"], "execute": True},
        )
        assert code == 200 and slow_applied["applied"] is True
        assert slow_applied["presets"][2]["cadence_minutes"] == 2880

        # Verify out-of-range cadence (>10080m) is rejected fail-closed with 409.
        bad_code, _ = request(
            route,
            {
                "binding_id": binding["binding_id"],
                "operation": "enable",
                "presets": [
                    {
                        "preset_id": "steward-stalled-pr-followthrough",
                        "enabled": True,
                        "cadence_minutes": 10081,
                    }
                ],
                "execute": False,
            },
        )
        assert bad_code == 409

        # Seed a cursor hash on delegation preset to prove unchecking preserves historical cursor.
        deleg_todo_id = applied["presets"][1]["todo_id"]
        update_goal_todo(
            registry_path=runtime.registry_path,
            runtime_root_arg=str(runtime.coordination_runtime_root),
            goal_id=actor["goal_id"],
            todo_id=deleg_todo_id,
            agent_id=actor["agent_id"],
            note="cursor-retained",
        )

        # 2. Uncheck ONLY steward-delegation-followthrough -> blocked, other 2 & custom remain open.
        pause_req = {
            "binding_id": binding["binding_id"],
            "operation": "enable",
            "presets": [{"preset_id": "steward-delegation-followthrough", "enabled": False}],
        }
        code, pause_prev = request(route, {**pause_req, "execute": False})
        assert code == 200
        code, paused = request(
            route,
            {**pause_req, "plan_id": pause_prev["plan"]["plan_id"], "execute": True},
        )
        assert code == 200 and paused["applied"] is True
        status_by_id = {p["preset_id"]: p["status"] for p in paused["presets"]}
        assert status_by_id == {
            "steward-portfolio-watch": "open",
            "steward-delegation-followthrough": "blocked",
            "steward-stalled-pr-followthrough": "open",
        }
        all_todos = {row["todo_id"]: row for row in StewardMonitor(runtime).todos(actor)}
        assert all_todos[deleg_todo_id]["status"] == "blocked"
        assert all_todos[deleg_todo_id]["note"] == "cursor-retained"
        assert all_todos[custom_todo_id]["status"] == "open"

        # 3. Verify health() exposes both backward-compatible singular monitor and 3 presets.
        health = managed.health(binding["binding_id"])
        assert health["monitor"]["todo_id"] == applied["monitor"]["todo_id"]
        assert health["scheduling_enabled"] is True
        assert {p["preset_id"]: p["enabled"] for p in health["presets"]} == {
            "steward-portfolio-watch": True,
            "steward-delegation-followthrough": False,
            "steward-stalled-pr-followthrough": True,
        }
    finally:
        server.shutdown()
        server.server_close()


def test_governance_replan_context_surfaces_steward_delegations_without_extra_timer(
    steward: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Managed Steward planning turns reuse evaluateDelegationObservation read-only."""
    from tests.test_native_steward_managed_mode import original, storage

    from loopx.capabilities.native_chat.steward_turn_context import governance_replan_context

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    _store, runtime, _, _transport, binding, _, _ = steward
    sid, managed = original(steward)
    storage(runtime, "sqlite")

    reg = json.loads(runtime.registry_path.read_text(encoding="utf-8"))
    reg["goals"].append(
        {
            "id": "planning-target-goal",
            "status": "active",
            "repo": str(tmp_path / "planning-target-goal"),
            "coordination": {"registered_agents": ["worker-a"]},
        }
    )
    runtime.registry_path.write_text(json.dumps(reg), encoding="utf-8")

    prep_preview = managed.prepare(binding["binding_id"], session_id=sid)["plan"]
    actor = managed.prepare(
        binding["binding_id"],
        session_id=sid,
        expected_plan_id=prep_preview["plan_id"],
        execute=True,
    )["actor"]
    host = SimpleNamespace(controller=runtime)

    current_time = datetime(2026, 12, 24, 15, 0, 0, tzinfo=timezone.utc)
    rows_state: dict[str, Any] = {"rows": [], "fail": False}

    def fake_query(
        root: Any,
        reg_path: Any,
        *,
        goal_ids: Any,
        owner_scope: bool,
        offset: int = 0,
        limit: int = 12,
        **_kwargs: Any,
    ) -> dict[str, Any]:
        del root, reg_path
        assert isinstance(owner_scope, bool)
        assert "planning-target-goal" in goal_ids
        if rows_state["fail"]:
            raise OSError("transient tracking store failure")
        page = rows_state["rows"][offset : offset + limit]
        return {
            "observed_at": current_time.isoformat(),
            "rows": [dict(row) for row in page],
            "matched": len(rows_state["rows"]),
            "coverage": {"scan_complete": True, "unreadable": 0},
        }

    monkeypatch.setattr(steward_monitor_signals, "now_utc", lambda: current_time)
    monkeypatch.setattr("loopx.capabilities.manager_context.tracking.query", fake_query)

    # 1. Idle (zero outgoing delegations) -> delegation_followthrough omitted to keep prompts lean.
    idle_ctx = governance_replan_context(host, actor, {})
    assert "delegation_followthrough" not in idle_ctx

    # 2. Stalled unacknowledged + interim milestone with remaining_work -> both surfaced via shared TS observer.
    stalled_req_id = "2" * 64
    interim_req_id = "3" * 64
    rows_state["rows"] = [
        {
            "request_id": stalled_req_id,
            "goal_id": "planning-target-goal",
            "agent_id": "worker-a",
            "request_revision": 1,
            "inbox_state": "pending",
            "delivery": {"status": "delivered", "at": "2026-12-24T09:00:00Z"},
            "read": {"status": "not_recorded", "at": None},
            "decision": {"status": "not_recorded", "at": None},
            "return_replies": [],
            "linked_todos": [],
            "warnings": [],
        },
        {
            "request_id": interim_req_id,
            "goal_id": "planning-target-goal",
            "agent_id": "worker-a",
            "request_revision": 1,
            "inbox_state": "awaiting_conclusion",
            "delivery": {"status": "delivered", "at": "2026-12-24T08:00:00Z"},
            "read": {"status": "supplied_to_receiver", "at": "2026-12-24T08:05:00Z"},
            "decision": {"status": "adopt", "at": "2026-12-24T08:10:00Z"},
            "remaining_work": {"summary": "Await review", "resume_when": "Review posted"},
            "return_replies": [
                {
                    "phase": "conclusion",
                    "result_key": "conclusion-001",
                    "request_revision": 1,
                    "recorded_at": "2026-12-24T13:30:00Z",
                    "remaining_work": {"summary": "Await review"},
                }
            ],
            "linked_todos": [{"todo_id": "todo_open_plan", "status": "open"}],
            "evidence_refs": ["pr-12330"],
            "warnings": [],
        },
    ]

    plan_ctx = governance_replan_context(host, actor, {})
    ft = plan_ctx.get("delegation_followthrough")
    assert isinstance(ft, dict)
    assert ft["observation_incomplete"] is False
    assert ft["summary"]["stalled_unacknowledged_count"] == 1
    assert ft["summary"]["interim_conclusion_count"] == 1
    assert ft["stalled_unacknowledged"][0]["request_id"] == stalled_req_id
    assert ft["stalled_unacknowledged"][0]["auto_nudge_eligible"] is True
    assert ft["stalled_unacknowledged"][0]["followup_key"] == f"{stalled_req_id}.1.unacknowledged"
    assert len(ft["interim_conclusions"]) == 1
    assert ft["interim_conclusions"][0]["request_id"] == interim_req_id
    assert ft["interim_conclusions"][0]["open_linked_todo_ids"] == ["todo_open_plan"]
    assert ft["interim_conclusions"][0]["evidence_refs"] == ["pr-12330"]

    # 3. Non-steward managed actors stay untouched (default-off parity).
    non_steward = {**actor, "schema_version": "loopx_managed_session_actor_v0"}
    assert "delegation_followthrough" not in governance_replan_context(host, non_steward, {})

    # 4. Transient read errors fail closed with observation_incomplete=True.
    rows_state["fail"] = True
    incomplete_ctx = governance_replan_context(host, actor, {})
    assert incomplete_ctx["delegation_followthrough"] == {"observation_incomplete": True}
