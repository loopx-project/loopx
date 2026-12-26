"""Linked Goal Todo writes must use the source authority, like Todo reads."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from canonical_authority_fixture import managed_module_sqlite_runtime, promoted_create_fixture
from loopx.control_plane.coordination.local_authority import (
    CanonicalAuthorityRequired,
    read_canonical_todos_if_promoted,
)
from loopx.global_registry import sync_project_registry_to_global
from loopx.rollout_event_log import rollout_event_log_path


@pytest.fixture(autouse=True, scope="module")
def _module_sqlite_runtime(tmp_path_factory):
    with managed_module_sqlite_runtime(tmp_path_factory, prefix="linked-todo-mut-rt-"):
        yield

REPO_ROOT = Path(__file__).resolve().parents[2]
GOAL = "goal-a"


def _run(registry: Path, runtime: Path | None, *arguments: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env.setdefault("LOOPX_USAGE_PING", "0")
    return subprocess.run(
        [
            sys.executable, "-m", "loopx.cli",
            "--registry", str(registry),
            *(("--runtime-root", str(runtime)) if runtime is not None else ()),
            "--format", "json",
            *arguments,
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
        env=env,
    )


def _cli(registry: Path, runtime: Path | None, *arguments: str):
    completed = _run(registry, runtime, *arguments)
    payload = json.loads(completed.stdout)
    return completed.returncode, payload


def _todo_ids(runtime: Path) -> list[str] | None:
    try:
        readback = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id=GOAL)
    except CanonicalAuthorityRequired:
        return None
    return [row["todo_id"] for row in readback.get("todos", [])]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_linked_goal_todo_add_and_claim_use_source_authority(tmp_path, monkeypatch, provider):
    registry, runtime, _ = promoted_create_fixture(
        tmp_path, provider=provider, registered_agents=["agent-a", "agent-b"],
    )
    machine = tmp_path / "machine"
    synced = sync_project_registry_to_global(
        registry_path=registry, runtime_root_override=str(machine), goal_id=GOAL,
    )
    assert synced["ok"], synced
    linked = Path(str(synced["global_registry"]))

    code, added = _cli(
        linked, None, "todo", "add", "--goal-id", GOAL, "--role", "agent",
        "--text", "Check the source totals", "--operation-id", "linked-add",
    )
    assert code == 0 and added["ok"] is True and added["added"] is True, added
    todo_id = added["todo_id"]
    assert _todo_ids(runtime) == [todo_id]
    assert _todo_ids(machine) in (None, [])

    listed_code, listed = _cli(
        registry, None, "todo", "list", "--goal-id", GOAL, "--todo-id", todo_id,
    )
    assert listed_code == 0, listed
    assert listed["todo"]["todo_id"] == todo_id
    assert listed["todo"].get("claimed_by") in (None, "")
    assert "Check the source totals" in listed["todo"]["text"]

    replay_code, replay = _cli(
        linked, None, "todo", "add", "--goal-id", GOAL, "--role", "agent",
        "--text", "Check the source totals", "--operation-id", "linked-add",
    )
    assert replay_code == 0 and replay["todo_id"] == todo_id, replay
    assert replay.get("already_exists") is True or replay.get("status") == "replayed"
    assert _todo_ids(runtime) == [todo_id]

    claim_code, claimed = _cli(
        linked, None, "todo", "claim", "--goal-id", GOAL, "--todo-id", todo_id,
        "--agent-id", "agent-b", "--claimed-by", "agent-b",
        "--claim-operation-id", "linked-claim",
    )
    assert claim_code == 0 and claimed["ok"] is True, claimed
    claimed_code, after_claim = _cli(
        registry, None, "todo", "list", "--goal-id", GOAL, "--todo-id", todo_id,
    )
    assert claimed_code == 0, after_claim
    assert after_claim["todo"]["claimed_by"] == "agent-b"
    assert _todo_ids(runtime) == [todo_id]
    assert _todo_ids(machine) in (None, [])

    override_code, override = _cli(
        linked, machine, "todo", "add", "--goal-id", GOAL, "--role", "agent",
        "--text", "Do not create this on the shared runtime",
        "--operation-id", "override-add",
    )
    assert override_code == 1 and override["ok"] is False, override
    assert _todo_ids(runtime) == [todo_id]

    hidden = registry.with_suffix(".unavailable")
    registry.rename(hidden)
    try:
        refused_code, refused = _cli(
            linked, None, "todo", "add", "--goal-id", GOAL, "--role", "agent",
            "--text", "Source is unavailable",
            "--operation-id", "missing-source-add",
        )
    finally:
        hidden.rename(registry)
    assert refused_code == 1 and refused["ok"] is False, refused
    assert "source_registry is unavailable" in refused["error"]
    assert _todo_ids(runtime) == [todo_id]
    assert not rollout_event_log_path(machine, GOAL).exists()
    source_log = rollout_event_log_path(runtime, GOAL).read_text(encoding="utf-8")
    assert "linked-add" in source_log or todo_id in source_log


def test_static_plan_batch_schema_ignores_unreadable_linked_source(tmp_path, monkeypatch):
    registry, _runtime, _state = promoted_create_fixture(
        tmp_path, provider="file", registered_agents=["agent-a"],
    )
    machine = tmp_path / "machine"
    synced = sync_project_registry_to_global(
        registry_path=registry, runtime_root_override=str(machine), goal_id=GOAL,
    )
    assert synced["ok"], synced
    linked = Path(str(synced["global_registry"]))
    hidden = registry.with_suffix(".unavailable")
    registry.rename(hidden)
    try:
        with_goal = _run(linked, None, "todo", "plan-batch", "--schema", "--goal-id", GOAL)
        without_goal = _run(linked, None, "todo", "plan-batch", "--schema")
        bound = _run(
            linked, None, "todo", "plan-batch", "--schema",
            "--goal-id", GOAL, "--agent-id", "agent-a", "--text", "Bind this checkpoint",
        )
    finally:
        hidden.rename(registry)
    assert with_goal.returncode == 0, with_goal.stdout
    assert without_goal.returncode == 0, without_goal.stdout
    assert with_goal.stdout == without_goal.stdout
    payload = json.loads(with_goal.stdout)
    assert payload["ok"] is True and payload["dry_run"] is True
    assert bound.returncode == 1
    refused = json.loads(bound.stdout)
    assert refused["ok"] is False
    assert "source_registry is unavailable" in refused["error"]
