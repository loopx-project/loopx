"""Freshness projection for expired and superseded Core Chat action proposals."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from loopx.chat_action_store import ChatActionStore
from loopx.chat_actions import ChatActionService
from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
from loopx.control_plane.todos.mutation_api import add_goal_todo, update_goal_todo
from loopx.global_registry import sync_project_registry_to_global
from tests.control_plane.canonical_authority_fixture import initialize_canonical_authority


def _setup_goal(tmp_path: Path, goal_id: str = "steward-hygiene-goal") -> tuple[Path, Path]:
    runtime = tmp_path / "runtime"
    project = tmp_path / "project"
    state = project / ".loopx" / "goals" / goal_id / "ACTIVE_GOAL_STATE.md"
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text("# Synthetic Steward Hygiene Goal\n", encoding="utf-8")
    registry = project / ".loopx" / "registry.json"
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text(
        json.dumps(
            {
                "schema_version": "0.1",
                "common_runtime_root": str(runtime),
                "goals": [
                    {
                        "id": goal_id,
                        "display_name": "Steward Hygiene Goal",
                        "repo": str(project),
                        "state_file": str(state.relative_to(project)),
                        "coordination": {"registered_agents": ["steward"]},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    initialize_canonical_authority(
        runtime,
        goal_id,
        build_todo_runtime_shadow_projection(goal_id=goal_id, todos=[], handoff_mode="soft_claim"),
        state_path=state,
        provider="sqlite",
    )
    assert sync_project_registry_to_global(
        registry_path=registry,
        runtime_root_override=str(runtime),
        goal_id=goal_id,
        dry_run=False,
    )["ok"]
    return runtime / "registry.global.json", runtime


def test_expired_context_expires_at_marks_proposal_stale_and_blocks_apply(tmp_path: Path) -> None:
    registry, runtime = _setup_goal(tmp_path)
    store = ChatActionStore(tmp_path / "actions")
    service = ChatActionService(
        store=store, registry_path=registry, runtime_root_override=runtime
    )
    past_iso = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat().replace("+00:00", "Z")
    future_iso = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat().replace("+00:00", "Z")

    expired = service.preview(
        {
            "action_kind": "todo.create",
            "summary": "Expired todo proposal",
            "idempotency_key": "expired-todo-1",
            "context": {"kind": "manager", "goal_id": "steward-hygiene-goal", "expires_at": past_iso},
            "normalized_parameters": {
                "goal_id": "steward-hygiene-goal",
                "text": "Expired proposal text",
                "priority": "P2",
                "start_execution": False,
            },
        }
    )
    fresh = service.preview(
        {
            "action_kind": "todo.create",
            "summary": "Fresh todo proposal",
            "idempotency_key": "fresh-todo-1",
            "context": {"kind": "manager", "goal_id": "steward-hygiene-goal", "expires_at": future_iso},
            "normalized_parameters": {
                "goal_id": "steward-hygiene-goal",
                "text": "Fresh proposal text",
                "priority": "P2",
                "start_execution": False,
            },
        }
    )

    loaded_expired = service.load(str(expired["proposal_id"]))
    assert loaded_expired is not None
    assert loaded_expired["status"] == "stale"
    assert isinstance(loaded_expired["stale"], dict)
    assert loaded_expired["stale"]["reason"] == "proposal_expired"

    loaded_fresh = service.load(str(fresh["proposal_id"]))
    assert loaded_fresh is not None
    assert loaded_fresh["status"] == "preview_ready"

    ready_only = service.list_proposals(goal_id=None, context_kind=None, status="preview_ready")
    assert [p["proposal_id"] for p in ready_only] == [fresh["proposal_id"]]

    stale_only = service.list_proposals(goal_id=None, context_kind=None, status="stale")
    assert [p["proposal_id"] for p in stale_only] == [expired["proposal_id"]]

    apply_res = service.apply(str(expired["proposal_id"]))
    assert apply_res["proposal"]["status"] == "stale"
    assert apply_res["proposal"]["stale"]["reason"] == "proposal_expired"


def test_monitor_update_marks_stale_when_target_todo_updated_after_proposal(tmp_path: Path) -> None:
    registry, runtime = _setup_goal(tmp_path)
    created = add_goal_todo(
        registry_path=registry,
        goal_id="steward-hygiene-goal",
        role="agent",
        text="Monitor stale open PRs",
        task_class="continuous_monitor",
        monitor_metadata={"cadence": "30m", "watch_only": True},
    )
    todo_id = str(created["todo_id"])

    store = ChatActionStore(tmp_path / "actions")
    service = ChatActionService(
        store=store, registry_path=registry, runtime_root_override=runtime
    )
    proposal = service.preview(
        {
            "action_kind": "monitor.update",
            "summary": "Edit monitor target",
            "idempotency_key": "monitor-edit-1",
            "context": {"kind": "manager", "goal_id": "steward-hygiene-goal"},
            "normalized_parameters": {
                "goal_id": "steward-hygiene-goal",
                "todo_id": todo_id,
                "agent_id": "steward",
                "operation": "edit",
                "target": "Proposed new target",
            },
        }
    )

    # Before the target monitor todo changes, proposal remains preview_ready.
    before = service.load(str(proposal["proposal_id"]))
    assert before is not None
    assert before["status"] == "preview_ready"

    # Backdate proposal.created_at slightly and update the canonical target todo so updated_at > created_at.
    raw_store = json.loads(store.path.read_text(encoding="utf-8"))
    raw_store["proposals"][str(proposal["proposal_id"])]["created_at"] = (
        datetime.now(timezone.utc) - timedelta(hours=1)
    ).isoformat().replace("+00:00", "Z")
    store.path.write_text(json.dumps(raw_store, ensure_ascii=False, indent=2), encoding="utf-8")

    update_goal_todo(
        registry_path=registry,
        goal_id="steward-hygiene-goal",
        role="agent",
        todo_id=todo_id,
        text="Already updated via CLI",
        agent_id="steward",
    )

    after = service.load(str(proposal["proposal_id"]))
    assert after is not None
    assert after["status"] == "stale"
    assert isinstance(after["stale"], dict)
    assert after["stale"]["reason"] == "target_todo_updated"
    assert after["stale"]["todo_id"] == todo_id

    ready_only = service.list_proposals(goal_id="steward-hygiene-goal", context_kind=None, status="preview_ready")
    assert ready_only == []

    apply_res = service.apply(str(proposal["proposal_id"]))
    assert apply_res["proposal"]["status"] == "stale"
    assert apply_res["proposal"]["stale"]["reason"] == "target_todo_updated"
