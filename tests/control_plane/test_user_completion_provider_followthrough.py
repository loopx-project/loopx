"""The public completion caller must carry dependent effects across promotion."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from canonical_authority_fixture import initialize_canonical_authority, managed_module_sqlite_runtime, read_fixture_todos
from test_todo_decision_scope_lifecycle import (
    AGENT_ID, GOAL_ID, PUBLISH_SCOPE, _add_target_and_gate, _write_fixture,
)
from loopx.control_plane.coordination.coordination_state_contract import (
    TODO_DOMAIN_READ_RECORD_SCHEMA_VERSION,
    TODO_DOMAIN_RECORD_FIELDS,
)
from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
from loopx.todos import add_goal_todo, complete_goal_todo, list_goal_todos, update_goal_todo

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True, scope="module")
def _module_sqlite_runtime(tmp_path_factory: pytest.TempPathFactory):
    with managed_module_sqlite_runtime(tmp_path_factory, prefix="user-completion-followthrough-"):
        yield


def _initialize_authority(
    runtime: Path,
    state: Path,
    provider: str,
    *,
    handoff_mode: str,
) -> None:
    rows = read_fixture_todos(state)
    projection = build_todo_runtime_shadow_projection(
        goal_id=GOAL_ID,
        handoff_mode=handoff_mode,
        todos=rows,
    )
    projection["todo_read_model"] = {
        **projection["todo_read_model"],
        "schema_version": TODO_DOMAIN_READ_RECORD_SCHEMA_VERSION,
        "contract_fields": list(TODO_DOMAIN_RECORD_FIELDS),
    }
    initialize_canonical_authority(
        runtime,
        GOAL_ID,
        projection,
        state_path=state,
        provider=provider,
    )


@pytest.mark.parametrize(
    "provider,outcome,source_status",
    [
        ("file", "approve", "open"),
        ("sqlite", "reject", "open"),
        ("file", "cancel", "open"),
        ("sqlite", "approve", "deferred"),
        ("file", "reject", "deferred"),
        ("sqlite", "cancel", "deferred"),
    ],
    ids=[
        "file-approve-open",
        "sqlite-reject-open",
        "file-cancel-open",
        "sqlite-approve-deferred",
        "file-reject-deferred",
        "sqlite-cancel-deferred",
    ],
)
def test_public_completion_commits_linked_decision(
    tmp_path: Path, provider, outcome, source_status,
):
    _, state, registry = _write_fixture(tmp_path)
    config = json.loads(registry.read_text())
    config["common_runtime_root"] = str(tmp_path / "runtime")
    registry.write_text(json.dumps(config))
    _initialize_authority(
        tmp_path / "runtime",
        state,
        provider,
        handoff_mode="soft_claim",
    )
    target, gate = _add_target_and_gate(
        registry, required_scopes=[PUBLISH_SCOPE], target_status="blocked",
    )
    if source_status == "deferred":
        update_goal_todo(
            registry_path=registry, goal_id=GOAL_ID, todo_id=gate["todo_id"],
            status="deferred", resume_when="capacity_available:owner_review", agent_id=AGENT_ID,
        )
    result = complete_goal_todo(
        registry_path=registry, goal_id=GOAL_ID, todo_id=gate["todo_id"],
        role="user", agent_id=AGENT_ID, decision_outcome=outcome,
        evidence="Synthetic owner decision for this exact action",
    )
    rows = {row["todo_id"]: row for row in list_goal_todos(
        registry_path=registry, goal_id=GOAL_ID)["todos"]}
    assert result["decision_outcome"] == outcome
    assert rows[gate["todo_id"]]["status"] == "done"
    dependent = rows[target["todo_id"]]
    assert dependent["claimed_by"] == AGENT_ID
    if outcome == "approve":
        assert dependent["status"] == "open"
        assert not dependent.get("required_decision_scopes")
        assert result["unblock_resume"]["state"] == "resumed"
        assert result["decision_scope_resolution"]["state"] == "resolved"
    else:
        assert dependent["status"] == "blocked"
        assert dependent["required_decision_scopes"]
        assert dependent["decision_scope_outcomes"][0]["outcome"] == outcome
        assert result["unblock_resume"]["state"] == (
            "decision_rejected" if outcome == "reject" else "decision_cancelled")


@pytest.mark.parametrize(
    "provider,cancel",
    [("file", False), ("sqlite", True)],
    ids=["file-complete", "sqlite-cancel"],
)
def test_public_action_closure_and_cli_cancel(tmp_path: Path, provider, cancel):
    _repo, state, registry = _write_fixture(tmp_path)
    config = json.loads(registry.read_text())
    config["common_runtime_root"] = str(tmp_path / "runtime")
    config["goals"][0]["coordination"]["handoff_mode"] = "hard_lease"
    registry.write_text(json.dumps(config))
    _initialize_authority(
        tmp_path / "runtime",
        state,
        provider,
        handoff_mode="hard_lease",
    )
    target = add_goal_todo(registry_path=registry, goal_id=GOAL_ID, role="agent",
        text="Continue after the user's observation", status="blocked", claimed_by=AGENT_ID)
    action = add_goal_todo(registry_path=registry, goal_id=GOAL_ID, role="user",
        text="Read the observation request", task_class="user_action", bound_agent=AGENT_ID,
        unblocks_todo_id=target["todo_id"])
    base = [sys.executable, "-m", "loopx.cli", "--format", "json", "--registry", str(registry),
            "todo", "complete", "--goal-id", GOAL_ID, "--todo-id", action["todo_id"], "--role", "user"]
    for actor, outcome in [("codex-review", "cancel"), (AGENT_ID, "approve"), (AGENT_ID, "reject")]:
        rejected = subprocess.run([*base, "--agent-id", actor, "--decision-outcome", outcome],
                                  capture_output=True, text=True, timeout=45, cwd=REPO)
        assert rejected.returncode != 0, rejected.stdout
        if actor == AGENT_ID:
            assert "decision_outcome is only valid" in rejected.stdout
            assert "handler failed unexpectedly" not in rejected.stdout
    command = [*base, "--agent-id", AGENT_ID, "--evidence", "Synthetic ordinary observation"]
    if cancel:
        command += ["--decision-outcome", "cancel"]
    result = subprocess.run(command, capture_output=True, text=True, timeout=45, cwd=REPO)
    assert result.returncode == 0, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    rows = {row["todo_id"]: row for row in list_goal_todos(
        registry_path=registry, goal_id=GOAL_ID)["todos"]}
    assert rows[action["todo_id"]]["status"] == "done"
    assert rows[target["todo_id"]]["status"] == ("blocked" if cancel else "open")
    assert rows[target["todo_id"]]["claimed_by"] == AGENT_ID
    assert not rows[target["todo_id"]].get("decision_scope_outcomes")
    assert payload["unblock_resume"]["state"] == ("decision_cancelled" if cancel else "resumed")
    replay = subprocess.run(command, capture_output=True, text=True, timeout=45, cwd=REPO)
    assert replay.returncode == 0, replay.stdout + replay.stderr
    assert rows == {row["todo_id"]: row for row in list_goal_todos(
        registry_path=registry, goal_id=GOAL_ID)["todos"]}


@pytest.mark.parametrize(
    "provider,method",
    [("file", "complete"), ("sqlite", "update")],
    ids=["file-complete", "sqlite-update"],
)
def test_public_gate_closure_without_decision_preserves_existing_contract(
    tmp_path: Path, provider, method,
):
    _repo, state, registry = _write_fixture(tmp_path)
    config = json.loads(registry.read_text())
    config["common_runtime_root"] = str(tmp_path / "runtime")
    config["goals"][0]["coordination"]["handoff_mode"] = "hard_lease"
    registry.write_text(json.dumps(config))
    _initialize_authority(
        tmp_path / "runtime",
        state,
        provider,
        handoff_mode="hard_lease",
    )
    target, gate = _add_target_and_gate(
        registry, required_scopes=[PUBLISH_SCOPE], target_status="blocked",
    )
    before = list_goal_todos(registry_path=registry, goal_id=GOAL_ID)["todos"]
    cli = [sys.executable, "-m", "loopx.cli", "--format", "json", "--registry", str(registry), "todo"]
    identity = ["--goal-id", GOAL_ID, "--todo-id", gate["todo_id"], "--agent-id", AGENT_ID]
    command = [*cli, method, *identity]
    if method == "complete":
        command += ["--role", "user", "--evidence", "Record closure without a decision"]
    else:
        command += ["--status", "done", "--no-follow-up", "--note", "Record closure without a decision"]
    closed = subprocess.run(command, capture_output=True, text=True, timeout=45, cwd=REPO)
    assert closed.returncode == 0, closed.stdout + closed.stderr
    payload = json.loads(closed.stdout)
    assert payload.get("decision_outcome") is None
    assert payload.get("decision_scope_resolution") is None
    assert payload.get("unblock_resume") is None
    after = {row["todo_id"]: row for row in list_goal_todos(
        registry_path=registry, goal_id=GOAL_ID)["todos"]}
    assert after[gate["todo_id"]]["status"] == "done"
    assert after[target["todo_id"]] == next(row for row in before if row["todo_id"] == target["todo_id"])
    replay = subprocess.run(command, capture_output=True, text=True, timeout=45, cwd=REPO)
    assert replay.returncode == 0, replay.stdout + replay.stderr
    assert after == {row["todo_id"]: row for row in list_goal_todos(
        registry_path=registry, goal_id=GOAL_ID)["todos"]}


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_public_approval_clears_prior_rejection_without_required_scope_and_unblocks_after_peer(
    tmp_path: Path, provider: str,
):
    _repo, state, registry = _write_fixture(tmp_path)
    config = json.loads(registry.read_text())
    config["common_runtime_root"] = str(tmp_path / "runtime")
    registry.write_text(json.dumps(config))
    _initialize_authority(
        tmp_path / "runtime",
        state,
        provider,
        handoff_mode="soft_claim",
    )
    target, first_gate = _add_target_and_gate(
        registry, required_scopes=[], target_status="blocked",
    )
    peer_action = add_goal_todo(
        registry_path=registry,
        goal_id=GOAL_ID,
        role="user",
        text="Confirm follow-up checklist",
        task_class="user_action",
        bound_agent=AGENT_ID,
        unblocks_todo_id=target["todo_id"],
    )
    rejected = complete_goal_todo(
        registry_path=registry,
        goal_id=GOAL_ID,
        todo_id=first_gate["todo_id"],
        role="user",
        agent_id=AGENT_ID,
        decision_outcome="reject",
        evidence="Initial draft declined",
    )
    assert rejected["unblock_resume"]["state"] == "decision_rejected"
    rows = {row["todo_id"]: row for row in list_goal_todos(
        registry_path=registry, goal_id=GOAL_ID)["todos"]}
    assert rows[target["todo_id"]]["decision_scope_outcomes"][0]["outcome"] == "reject"

    second_gate = add_goal_todo(
        registry_path=registry,
        goal_id=GOAL_ID,
        role="user",
        text="Approve revised publish release",
        task_class="user_gate",
        blocks_agent=AGENT_ID,
        decision_scope=PUBLISH_SCOPE,
        unblocks_todo_id=target["todo_id"],
    )
    approved = complete_goal_todo(
        registry_path=registry,
        goal_id=GOAL_ID,
        todo_id=second_gate["todo_id"],
        role="user",
        agent_id=AGENT_ID,
        decision_outcome="approve",
        evidence="Revised draft approved",
    )
    assert approved["unblock_resume"]["state"] == "other_user_blockers_active"
    rows = {row["todo_id"]: row for row in list_goal_todos(
        registry_path=registry, goal_id=GOAL_ID)["todos"]}
    assert not rows[target["todo_id"]].get("decision_scope_outcomes")

    resumed = complete_goal_todo(
        registry_path=registry,
        goal_id=GOAL_ID,
        todo_id=peer_action["todo_id"],
        role="user",
        agent_id=AGENT_ID,
        evidence="Checklist completed",
    )
    assert resumed["unblock_resume"]["state"] == "resumed"
    rows = {row["todo_id"]: row for row in list_goal_todos(
        registry_path=registry, goal_id=GOAL_ID)["todos"]}
    assert rows[target["todo_id"]]["status"] == "open"
    assert not rows[target["todo_id"]].get("decision_scope_outcomes")
