"""Freshness projection for expired and superseded Core Chat action proposals."""
from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from loopx.control_plane.collaboration.action_store import ChatActionStore
from loopx.chat.actions import ChatActionService
from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
from loopx.control_plane.todos.mutation_api import add_goal_todo, update_goal_todo
from loopx.global_registry import sync_project_registry_to_global
from tests.control_plane.canonical_authority_fixture import initialize_canonical_authority


def _setup_goal(tmp_path: Path, goal_id: str = "steward-hygiene-goal") -> tuple[Path, Path]:
    runtime = tmp_path / "runtime"
    project = tmp_path / "project"
    state = project / ".loopx" / "goals" / goal_id / "ACTIVE_GOAL_STATE.md"
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(
        "---\nstatus: active\nupdated_at: 2026-01-01T00:00:00+00:00\n---\n\n"
        "# Synthetic Steward Hygiene Goal\n\n"
        "## Objective\n\nExercise proposal freshness.\n\n"
        "## Agent Todo\n\n## User Todo\n",
        encoding="utf-8",
    )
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
                        "domain": "steward-hygiene",
                        "status": "active",
                        "repo": str(project),
                        "state_file": str(state.relative_to(project)),
                        "adapter": {"kind": "generic_project_goal_v0", "status": "connected"},
                        "authority_sources": [],
                        "coordination": {"registered_agents": ["steward"], "agent_model": "peer_v1"},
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


def test_no_change_monitor_poll_preserves_pending_edit_and_recoverable_stale_fence(tmp_path: Path) -> None:
    """A routine no-change `quota monitor-poll` must NOT hide a pending edit or its regenerate path."""
    registry, runtime = _setup_goal(tmp_path)
    project_registry = tmp_path / "project" / ".loopx" / "registry.json"
    created = add_goal_todo(
        registry_path=registry,
        goal_id="steward-hygiene-goal",
        role="agent",
        text="Monitor open PRs",
        task_class="continuous_monitor",
        claimed_by="steward",
        monitor_metadata={
            "cadence": "30m",
            "watch_only": True,
            "target_key": "open-prs",
            "next_due_at": "2026-01-01T00:00:00Z",
            "last_result_hash": "unchanged-digest-1",
        },
    )
    todo_id = str(created["todo_id"])

    store = ChatActionStore(tmp_path / "actions")
    service = ChatActionService(
        store=store, registry_path=registry, runtime_root_override=runtime
    )
    proposal = service.preview(
        {
            "action_kind": "monitor.update",
            "summary": "Edit monitor cadence/target",
            "idempotency_key": "monitor-edit-poll-1",
            "context": {"kind": "manager", "goal_id": "steward-hygiene-goal"},
            "normalized_parameters": {
                "goal_id": "steward-hygiene-goal",
                "todo_id": todo_id,
                "agent_id": "steward",
                "operation": "edit",
                "target": "Monitor open PRs with stricter filter",
            },
        }
    )
    proposal_id = str(proposal["proposal_id"])
    assert isinstance(proposal.get("context"), dict)
    assert proposal["context"].get("target_monitor_config_digest")

    # Also simulate a legacy monitor.update proposal lacking target_monitor_config_digest.
    legacy = service.preview(
        {
            "action_kind": "monitor.update",
            "summary": "Legacy monitor edit",
            "idempotency_key": "monitor-edit-poll-legacy-1",
            "context": {"kind": "manager", "goal_id": "steward-hygiene-goal"},
            "normalized_parameters": {
                "goal_id": "steward-hygiene-goal",
                "todo_id": todo_id,
                "agent_id": "steward",
                "operation": "edit",
                "target": "Legacy edit target",
            },
        }
    )
    legacy_id = str(legacy["proposal_id"])
    raw_store = json.loads(store.path.read_text(encoding="utf-8"))
    past_created = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat().replace("+00:00", "Z")
    raw_store["proposals"][proposal_id]["created_at"] = past_created
    raw_store["proposals"][legacy_id]["created_at"] = past_created
    raw_store["proposals"][legacy_id]["context"].pop("target_monitor_config_digest", None)
    store.path.write_text(json.dumps(raw_store, ensure_ascii=False, indent=2), encoding="utf-8")

    # Run a REAL no-change `quota monitor-poll` advancing updated_at & next_due_at without changing config.
    poll_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.cli",
            "--format",
            "json",
            "--registry",
            str(project_registry),
            "--runtime-root",
            str(runtime),
            "quota",
            "monitor-poll",
            "--goal-id",
            "steward-hygiene-goal",
            "--agent-id",
            "steward",
            "--todo-id",
            todo_id,
            "--target-key",
            "open-prs",
            "--result-hash",
            "unchanged-digest-1",
            "--execute",
        ],
        text=True,
        capture_output=True,
        check=False,
    )
    assert poll_proc.returncode == 0, f"stdout={poll_proc.stdout}\nstderr={poll_proc.stderr}"
    poll_payload = json.loads(poll_proc.stdout)
    assert poll_payload["ok"] is True

    # Neither proposal may be marked target_todo_updated or hidden by a routine no-change poll.
    loaded = service.load(proposal_id)
    assert loaded is not None and loaded["status"] == "preview_ready"
    loaded_legacy = service.load(legacy_id)
    assert loaded_legacy is not None and loaded_legacy["status"] == "preview_ready"
    ready_ids = {p["proposal_id"] for p in service.list_proposals(goal_id="steward-hygiene-goal", context_kind=None, status="preview_ready")}
    assert {proposal_id, legacy_id}.issubset(ready_ids)

    # Clicking apply on the old preview still triggers the canonical compare-and-write fence,
    # transitioning to ordinary recoverable `stale` (NOT `target_todo_updated`), and `regenerate`
    # creates a fresh applyable preview from the updated monitor revision.
    apply_res = service.apply(proposal_id)
    assert apply_res["proposal"]["status"] == "stale"
    stale_info = apply_res["proposal"].get("stale") or {}
    assert stale_info.get("reason") not in {"target_todo_updated", "proposal_expired"}

    regenerated = service.regenerate(proposal_id)
    assert regenerated["status"] == "preview_ready"
    assert regenerated["regenerated_from"] == proposal_id
    applied_after_regen = service.apply(str(regenerated["proposal_id"]))
    assert applied_after_regen["proposal"]["status"] == "applied"


def test_monitor_update_marks_stale_when_unobserved_monitor_target_key_changes(tmp_path: Path) -> None:
    """Replacing target_key on an unobserved monitor supersedes pending edits for the old target."""
    registry, runtime = _setup_goal(tmp_path)
    created = add_goal_todo(
        registry_path=registry,
        goal_id="steward-hygiene-goal",
        role="agent",
        text="Monitor stale open PRs",
        task_class="continuous_monitor",
        claimed_by="steward",
        monitor_metadata={
            "target_key": "open-prs-v1",
            "cadence": "30m",
            "watch_only": True,
        },
    )
    todo_id = str(created["todo_id"])

    store = ChatActionStore(tmp_path / "actions")
    service = ChatActionService(
        store=store, registry_path=registry, runtime_root_override=runtime
    )
    proposal = service.preview(
        {
            "action_kind": "monitor.update",
            "summary": "Change monitor cadence",
            "idempotency_key": "monitor-edit-target-key-1",
            "context": {"kind": "manager", "goal_id": "steward-hygiene-goal"},
            "normalized_parameters": {
                "goal_id": "steward-hygiene-goal",
                "todo_id": todo_id,
                "agent_id": "steward",
                "operation": "edit",
                "cadence": "15m",
            },
        }
    )
    proposal_id = str(proposal["proposal_id"])
    before = service.load(proposal_id)
    assert before is not None and before["status"] == "preview_ready"

    # Update ONLY target_key on the unobserved monitor through canonical Todo mutation.
    update_goal_todo(
        registry_path=registry,
        goal_id="steward-hygiene-goal",
        role="agent",
        todo_id=todo_id,
        monitor_metadata={"target_key": "open-prs-v2"},
        agent_id="steward",
    )

    after = service.load(proposal_id)
    assert after is not None
    assert after["status"] == "stale"
    assert isinstance(after["stale"], dict)
    assert after["stale"]["reason"] == "target_todo_updated"
    assert after["stale"]["superseded_by"] == "monitor_config_changed"
    assert after["stale"]["todo_id"] == todo_id
    assert service.list_proposals(goal_id="steward-hygiene-goal", context_kind=None, status="preview_ready") == []

    apply_res = service.apply(proposal_id)
    assert apply_res["proposal"]["status"] == "stale"
    assert apply_res["proposal"]["stale"]["reason"] == "target_todo_updated"
