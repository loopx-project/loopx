"""A file gate created before its dependent is repairable through the public CLI."""
from __future__ import annotations

import json

import pytest

from tests.control_plane.canonical_authority_fixture import (
    managed_module_sqlite_runtime,
    promoted_create_fixture,
)
from loopx.control_plane.coordination.local_authority import read_canonical_todos_if_promoted
from loopx.control_plane.testing.canary_harness import run_json_cli, run_json_cli_result


@pytest.fixture(autouse=True, scope="module")
def _module_sqlite_runtime(tmp_path_factory: pytest.TempPathFactory):
    with managed_module_sqlite_runtime(tmp_path_factory, prefix="user-gate-resume-cli-"):
        yield


@pytest.fixture
def tmp_path(case_mktemp):
    # The hashed SQLite filename must fit under the native Windows path limit.
    return case_mktemp("gate")


@pytest.mark.parametrize(("provider", "invalid_target", "dry_run"), [
    pytest.param("file", "missing", True, id="file-missing-preview"),
    pytest.param("sqlite", "other_lane", False, id="sqlite-other-lane-write"),
])
def test_gate_first_link_rejects_invalid_target_without_consuming_link(
    tmp_path, provider, invalid_target, dry_run,
):
    registry, runtime, state = promoted_create_fixture(
        tmp_path, provider=provider, handoff_mode="hard_lease", registered_agents=["agent-a", "agent-b"])

    def cli(*args):
        return run_json_cli(*args, "--goal-id", "goal-a", registry_path=registry, runtime_root=runtime)

    def snapshot():
        return read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="goal-a", include_leases=True)

    gate = cli("todo", "add", "--role", "user", "--task-class", "user_gate", "--agent-id", "agent-a",
        "--decision-scope", "resource:action:prices_file", "--text", "Provide prices")
    target = cli("todo", "add", "--role", "agent", "--task-class", "advancement_task", "--claimed-by", "agent-a",
        "--status", "blocked", "--required-decision-scope", "resource:action:prices_file",
        "--resume-when", f"todo_done:{gate['todo_id']}", "--text", "Use the supplied prices")
    invalid_id = "todo_missing"
    if invalid_target == "other_lane":
        invalid_id = cli("todo", "add", "--role", "agent", "--task-class", "advancement_task",
            "--claimed-by", "agent-b", "--status", "blocked", "--required-decision-scope", "resource:action:prices_file",
            "--resume-when", f"todo_done:{gate['todo_id']}", "--text", "Work outside the gate's lane")["todo_id"]

    before, state_before = snapshot(), state.read_bytes()
    link_args = ("todo", "update", "--role", "user", "--todo-id", gate["todo_id"], "--agent-id", "agent-a",
        "--update-operation-id", "link-file-gate", "--update-expected-provider-revision", before["provider_revision"])
    code, rejected = run_json_cli_result(*link_args, "--goal-id", "goal-a", "--unblocks-todo-id", invalid_id,
        *(("--dry-run",) if dry_run else ()), registry_path=registry, runtime_root=runtime)
    assert code != 0, rejected
    assert rejected["reason_code"] == "user_gate_link_target_invalid"
    assert snapshot() == before
    assert state.read_bytes() == state_before

    valid_link = (*link_args, "--unblocks-todo-id", target["todo_id"])
    assert cli(*valid_link, "--dry-run")["status"] == "planned"
    assert snapshot() == before
    assert cli(*valid_link)["status"] == "applied"
    assert cli(*valid_link)["status"] == "replayed"
    linked = cli("todo", "list", "--todo-id", gate["todo_id"])["todo"]
    assert linked["unblocks_todo_id"] == target["todo_id"]
    assert linked["status"] == "open"
    dependent = cli("todo", "list", "--todo-id", target["todo_id"])["todo"]
    assert dependent["status"] == "blocked"
    assert dependent["required_decision_scopes"]
    completed = cli("todo", "complete", "--role", "user", "--todo-id", gate["todo_id"], "--agent-id", "agent-a",
        "--decision-outcome", "approve", "--evidence", "Synthetic owner approval for the requested prices")
    assert completed["unblock_resume"]["state"] == "resumed"
    dependent = cli("todo", "list", "--todo-id", target["todo_id"])["todo"]
    assert dependent["status"] == "open" and dependent["required_decision_scopes"] == []
    assert cli("todo", "claim", "--todo-id", target["todo_id"], "--agent-id", "agent-a", "--claimed-by", "agent-a",
        "--claim-operation-id", "corrected-work")["execution_managed"] is True


@pytest.mark.parametrize("provider,target_status", [("file", "open"), ("sqlite", "blocked")])
def test_gate_first_link_consumes_scope_and_resumes_dependent(tmp_path, provider, target_status):
    registry, runtime, state = promoted_create_fixture(
        tmp_path, provider=provider, handoff_mode="hard_lease", registered_agents=["agent-a", "agent-b"])

    def cli(*args):
        return run_json_cli(*args, "--goal-id", "goal-a", registry_path=registry, runtime_root=runtime)

    def snapshot():
        return read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="goal-a", include_leases=True)

    gate = cli("todo", "add", "--role", "user", "--task-class", "user_gate", "--agent-id", "agent-a",
        "--decision-scope", "resource:action:prices_file", "--text", "Provide inputs/prices.json")
    target = cli("todo", "add", "--role", "agent", "--task-class", "advancement_task", "--claimed-by", "agent-a",
        "--status", target_status, "--required-decision-scope", "resource:action:prices_file",
        "--resume-when", f"todo_done:{gate['todo_id']}", "--text", "Calculate inventory value with supplied prices")
    before = snapshot()
    link_args = ("todo", "update", "--role", "user", "--todo-id", gate["todo_id"], "--agent-id", "agent-a",
        "--unblocks-todo-id", target["todo_id"], "--update-operation-id", "link-file-gate",
        "--update-expected-provider-revision", before["provider_revision"])
    assert cli(*link_args, "--dry-run")["status"] == "planned"
    assert snapshot() == before
    assert cli(*link_args)["status"] == "applied"
    assert cli(*link_args)["status"] == "replayed"
    linked = snapshot()
    assert linked["leases"] == before["leases"]
    assert cli("todo", "list", "--todo-id", target["todo_id"])["todo"]["required_decision_scopes"]

    prices = state.parents[3] / "inputs" / "prices.json"
    prices.parent.mkdir()
    prices.write_text('{"item": 125}\n', encoding="utf-8")
    assert json.loads(prices.read_text(encoding="utf-8")) == {"item": 125}
    completed = cli("todo", "complete", "--role", "user", "--todo-id", gate["todo_id"], "--agent-id", "agent-a",
        "--decision-outcome", "approve", "--evidence", "Requested prices file is present with integer prices")
    assert completed["decision_scope_resolution"]["remaining_required_decision_scopes"] == []
    assert completed["unblock_resume"]["state"] == ("resumed" if target_status == "blocked" else "target_not_blocked")
    resumed = cli("todo", "list", "--todo-id", target["todo_id"])["todo"]
    assert resumed["status"] == "open"
    assert resumed["claimed_by"] == "agent-a"
    assert resumed["required_decision_scopes"] == []
    assert resumed["resume_condition"]["satisfied"] is True
    claim = cli("todo", "claim", "--todo-id", target["todo_id"], "--agent-id", "agent-a", "--claimed-by", "agent-a",
        "--claim-operation-id", "resume-value-work")
    assert claim["execution_managed"] is True

    denied, _ = run_json_cli_result("todo", "update", "--role", "user", "--goal-id", "goal-a",
        "--todo-id", gate["todo_id"], "--agent-id", "agent-a", "--unblocks-todo-id", "todo_other",
        registry_path=registry, runtime_root=runtime)
    assert denied != 0
