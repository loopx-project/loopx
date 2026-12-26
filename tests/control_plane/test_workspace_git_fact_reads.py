"""Real Git layout reads stay fresh without repeating a root within a capture."""
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from loopx.control_plane.agents import workspace_guard as owner
from tests.control_plane.canonical_authority_fixture import (
    initialize_canonical_source_fixture,
    isolate_sqlite_runtime,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def git(path, *args):
    return subprocess.check_output(["git", "-C", str(path), *args], text=True).strip()


@pytest.fixture
def workspaces(tmp_path):
    canonical = tmp_path / "canonical"
    canonical.mkdir()
    git(canonical, "init", "-q")
    git(canonical, "config", "user.name", "Git fact fixture")
    git(canonical, "config", "user.email", "fixture@example.test")
    git(canonical, "remote", "add", "origin", "https://github.com/example/workspace.git")
    git(canonical, "commit", "-q", "--allow-empty", "-m", "Initial fixture")
    peer = tmp_path / "peer"
    git(canonical, "worktree", "add", "-q", "-b", "peer", str(peer))
    nested = peer / "nested"
    nested.mkdir()
    return canonical, peer, nested


def observe_git_processes(monkeypatch):
    original = subprocess.run
    calls = []

    def observed(argv, *args, **kwargs):
        if argv[0] == "git":
            calls.append(argv)
        return original(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", observed)
    return calls


def test_nested_delivery_captures_fresh_facts_within_git_process_budget(workspaces, monkeypatch):
    canonical, _, nested = workspaces
    calls = observe_git_processes(monkeypatch)
    snapshot = owner.capture_delivery_workspace(nested)
    assert snapshot["workspace_kind"] == "independent_git_worktree"
    assert snapshot["task_repository"] == "git:github.com/example/workspace"
    assert snapshot["workspace_revision_digest"]
    assert len(calls) <= 2
    primary_subdir = canonical / "nested"
    primary_subdir.mkdir()
    assert owner.capture_delivery_workspace(primary_subdir)["workspace_kind"] == "canonical_checkout"
    calls.clear()
    assert owner.linked_goal_repository(primary_subdir, nested) == snapshot["task_repository"]
    assert len(calls) <= 3
    assert owner.linked_goal_repository(canonical, nested) is None


def test_unborn_checkout_has_no_invented_revision(tmp_path):
    git(tmp_path, "init", "-q")
    git(tmp_path, "remote", "add", "origin", "https://github.com/example/unborn.git")
    snapshot = owner.capture_delivery_workspace(tmp_path)
    assert snapshot["workspace_kind"] == "canonical_checkout"
    assert not snapshot.get("workspace_revision_digest")


def test_delivery_snapshot_uses_requested_checkout_inside_git_hook(workspaces, monkeypatch):
    canonical, peer, nested = workspaces
    git(peer, "commit", "-q", "--allow-empty", "-m", "Peer delivery")
    expected = owner.capture_delivery_workspace(nested)
    assert expected["workspace_kind"] == "independent_git_worktree"
    assert expected["workspace_revision_digest"] != owner.capture_delivery_workspace(canonical)["workspace_revision_digest"]

    monkeypatch.setenv("GIT_DIR", str(canonical / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(canonical))
    monkeypatch.setenv("GIT_COMMON_DIR", str(canonical / ".git"))
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "remote.origin.url")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "https://github.com/example/parent.git")

    assert owner.capture_delivery_workspace(nested) == expected


def test_single_agent_guidance_does_not_impose_multi_peer_workspace_gate(workspaces):
    canonical, peer, _ = workspaces
    todo = {"task_repository": "git:github.com/example/workspace", "required_write_scopes": ["src/**"]}
    # Real Git facts: one agent may use this checkout; shared peer writes still
    # require the independent worktree and retain the same repository binding.
    identity = {"agent_id": "peer", "registered_agents": ["peer"]}
    assert owner.build_agent_workspace_guard({}, identity, selected_todo=todo, current_path=canonical) is None
    identity["registered_agents"] = ["lead", "peer"]
    assert owner.build_agent_workspace_guard({}, identity, selected_todo=todo, current_path=canonical)["blocks_delivery"] is True
    assert owner.build_agent_workspace_guard({}, identity, selected_todo=todo, current_path=peer) is None


def test_next_capture_rechecks_head_and_origin_without_cross_request_cache(workspaces):
    _, peer, nested = workspaces
    first = owner.capture_delivery_workspace(nested)
    git(peer, "commit", "-q", "--allow-empty", "-m", "Next fixture revision")
    second = owner.capture_delivery_workspace(nested)
    assert first["workspace_revision_digest"] != second["workspace_revision_digest"]
    git(peer, "remote", "set-url", "origin", "https://github.com/example/other.git")
    third = owner.capture_delivery_workspace(nested)
    assert third["task_repository"] == "git:github.com/example/other"


def test_peer_guard_reuses_only_current_root_and_rechecks_foreign_origin(workspaces, monkeypatch):
    canonical, peer, nested = workspaces
    calls = observe_git_processes(monkeypatch)
    identity = {"agent_id": "peer", "registered_agents": ["lead", "peer"]}
    todo = {"task_repository": "git:github.com/example/workspace", "required_write_scopes": ["src/**"]}

    def guard(path):
        return owner.build_agent_workspace_guard({}, identity, selected_todo=todo, current_path=path)

    assert guard(nested) is None
    assert len(calls) <= 2
    assert guard(canonical)["current_workspace"] == "canonical_checkout"
    git(peer, "remote", "set-url", "origin", "https://github.com/example/other.git")
    assert guard(nested)["current_workspace"] == "foreign_git_worktree"


@pytest.mark.parametrize("output", [None, ".git", "missing\n.\n..", "{root}\n.\n..\ninvalid-revision"])
def test_layout_failure_still_refuses_delivery(workspaces, monkeypatch, output):
    canonical, _, nested = workspaces
    original = owner._git_command_output

    def failed(path, *args):
        if "--git-dir" in args:
            return output and output.format(root=path)
        return original(path, *args)

    monkeypatch.setattr(owner, "_git_command_output", failed)
    assert owner.capture_delivery_workspace(nested) is None
    guard = owner.build_agent_workspace_guard(
        {}, {"agent_id": "peer", "registered_agents": ["lead", "peer"]},
        selected_todo={"task_repository": "git:github.com/example/workspace", "required_write_scopes": ["src/**"]},
        current_path=nested,
    )
    assert guard["blocks_delivery"] is True
    git(canonical, "remote", "remove", "origin")
    assert owner.capture_delivery_workspace(
        canonical, local_project_root=canonical, local_goal_id="fixture",
    ) is None


def test_plain_goal_cannot_keep_its_local_receipt_after_a_broken_checkout_appears(tmp_path, monkeypatch):
    calls = observe_git_processes(monkeypatch)
    local = {"local_project_root": tmp_path, "local_goal_id": "fixture"}
    assert owner.capture_delivery_workspace(tmp_path, **local)["workspace_kind"] == "local_goal_workspace"
    assert len(calls) <= 2
    nested = tmp_path / "nested"
    nested.mkdir()
    child = nested / "child"
    child.mkdir()
    (nested / ".git").write_text("gitdir: missing-registration\n")
    assert owner.capture_delivery_workspace(child, **local) is None
    (nested / ".git").rename(tmp_path / ".git")
    assert owner.capture_delivery_workspace(nested, **local) is None
    assert owner.capture_delivery_workspace(tmp_path, **local) is None


def test_selected_peer_admission_tracks_delivery_isolation(workspaces):
    canonical, peer, _ = workspaces
    agents = ["lead", "peer"]
    goal = {"id": "project", "repo": str(canonical), "coordination": {"registered_agents": agents}}
    identity = {"agent_id": "peer", "registered_agents": agents}
    todo = {"task_class": "advancement_task", "todo_id": "todo_12345678", "action_kind": "validate"}

    def guard(item, path=canonical):
        return owner.build_agent_workspace_guard(goal, identity, selected_todo=item, current_path=path)

    assert guard(todo)["current_workspace"] == "canonical_checkout"
    assert guard(todo, peer) is None
    assert guard({**todo, "continuation_policy": "same_agent_non_delivery"}) is None
    assert guard({**todo, "action_kind": "verify", "required_capabilities": ["filesystem_read"]}) is None
    assert guard({**todo, "task_class": "continuous_monitor"}) is None
    assert guard({**todo, "required_capabilities": ["filesystem_write"]})["blocks_delivery"]
    goal["workspace_guard_policy"] = {"peer_independent_worktree_required": False}
    assert guard(todo) is None
    goal["workspace_guard_policy"] = {"peer_independent_worktree_required": True}
    assert guard({**todo, "action_kind": "verify", "required_capabilities": ["filesystem_read"]})["blocks_delivery"]


def test_quota_reads_registered_layout_once_and_rechecks_replaced_checkout(workspaces, monkeypatch):
    from loopx.control_plane.quota.should_run import build_quota_should_run
    from loopx.control_plane.testing.quota_fixtures import quota_status_payload, quota_todo_item

    canonical, peer, _ = workspaces
    todo = quota_todo_item(
        todo_id="todo_workspace001", index=1, priority="P1", title="Implement the change.",
        claimed_by="peer", required_write_scopes=["src/**"],
    )
    status = quota_status_payload(
        goal_id="project", status="active", agent_todo_items=[todo], recommended_action=todo["text"],
        coordination={"agent_model": "peer_v1", "registered_agents": ["lead", "peer"], "write_scope": ["src/**"]},
        claim_scope_agent_id="peer", goal_extra={"repo": str(canonical)},
    )
    calls = observe_git_processes(monkeypatch)

    def decide():
        return build_quota_should_run(status, goal_id="project", agent_id="peer", workspace_path=peer)

    packet = decide()
    assert packet["normal_delivery_allowed"] is True
    assert packet["delivery_workspace_isolation"]["identity_kind"] == "git_repository"
    assert len([argv for argv in calls if argv[1:4] == ["-C", str(canonical), "rev-parse"]]) == 1

    # The registered checkout can change even with the same path and origin.
    moved = canonical.rename(canonical.with_name("previous"))
    git(canonical.parent, "init", "-q", str(canonical))
    git(canonical, "remote", "add", "origin", "https://github.com/example/workspace.git")
    git(moved, "worktree", "repair", str(peer))
    assert git(peer, "rev-parse", "--show-toplevel") == str(peer)
    changed = decide()
    assert changed["normal_delivery_allowed"] is False
    assert changed["workspace_guard"]["current_workspace"] == "foreign_git_worktree"


def test_goal_repository_fallback_resolves_each_worktree_once(workspaces, monkeypatch):
    canonical, _, nested = workspaces
    calls = observe_git_processes(monkeypatch)
    assert owner.build_agent_workspace_guard(
        {"repo": str(canonical)}, {"agent_id": "peer", "registered_agents": ["lead", "peer"]},
        selected_todo={"required_write_scopes": ["src/**"]}, current_path=nested,
    ) is None
    assert len(calls) <= 2
    canonical_subdir = canonical / "ordinary-subdir"
    canonical_subdir.mkdir()
    guard = owner.build_agent_workspace_guard(
        {"repo": str(canonical)}, {"agent_id": "peer", "registered_agents": ["lead", "peer"]},
        selected_todo={"action_kind": "validate", "required_write_scopes": ["src/**"]},
        current_path=canonical_subdir,
    )
    assert guard is not None and guard["current_workspace"] == "canonical_checkout"


@pytest.mark.parametrize("nested", [False, True])
def test_foreign_worktree_explains_missing_cross_repository_binding(workspaces, tmp_path, nested):
    canonical, _, _ = workspaces
    foreign = (canonical if nested else tmp_path) / "foreign"
    foreign.mkdir()
    git(foreign, "init", "-q")
    git(foreign, "remote", "add", "origin", "https://github.com/example/foreign.git")
    identity = {"agent_id": "peer", "registered_agents": ["lead", "peer"]}

    guard = owner.build_agent_workspace_guard(
        {"repo": str(canonical)}, identity,
        selected_todo={"action_kind": "implement"}, current_path=foreign,
    )

    assert guard["current_workspace"] == "foreign_git_worktree"
    assert guard["repository_source"] == "goal.repo"
    assert "loopx todo update --task-repository <credential-free-git-identity>" in guard["required_action"]
    assert "Goal repository" in guard["required_action"]


def test_foreign_worktree_with_explicit_mismatched_task_repository_keeps_move_guidance(workspaces, tmp_path):
    canonical, _, _ = workspaces
    foreign = tmp_path / "foreign-bound"
    foreign.mkdir()
    git(foreign, "init", "-q")
    git(foreign, "remote", "add", "origin", "https://github.com/example/foreign.git")
    identity = {"agent_id": "peer", "registered_agents": ["lead", "peer"]}

    guard = owner.build_agent_workspace_guard(
        {"repo": str(canonical)},
        identity,
        selected_todo={
            "action_kind": "implement",
            "task_repository": "git:github.com/example/other",
        },
        current_path=foreign,
    )

    assert guard["current_workspace"] == "foreign_git_worktree"
    assert guard["repository_source"] == "selected_todo.task_repository"
    assert "--task-repository" not in guard["required_action"]
    assert "create or switch to an independent git worktree/branch" in guard["required_action"]


@pytest.mark.parametrize("task_repository", [None, "git:github.com/example/other"])
def test_foreign_worktree_progressive_initial_read_surfaces_missing_binding_guidance(
    tmp_path, monkeypatch, task_repository,
):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project = tmp_path / "goal-repo"
    project.mkdir()
    git(project, "init", "-q")
    git(project, "config", "user.name", "Git fact fixture")
    git(project, "config", "user.email", "fixture@example.test")
    git(project, "remote", "add", "origin", "https://github.com/example/workspace.git")
    git(project, "commit", "-q", "--allow-empty", "-m", "Initial goal commit")

    foreign_repo = tmp_path / "foreign-repo"
    foreign_repo.mkdir()
    git(foreign_repo, "init", "-q")
    git(foreign_repo, "config", "user.name", "Git fact fixture")
    git(foreign_repo, "config", "user.email", "fixture@example.test")
    git(foreign_repo, "remote", "add", "origin", "https://github.com/example/foreign.git")
    git(foreign_repo, "commit", "-q", "--allow-empty", "-m", "Initial foreign commit")
    foreign = project / "foreign-worktree"
    git(foreign_repo, "worktree", "add", "-q", "--detach", str(foreign))

    runtime = tmp_path / "runtime"
    goal_id = "foreign-repo-hint-fixture"
    agent_id = "peer"
    todo_id = "todo_foreign_repo_hint"
    state_rel = f".codex/goals/{goal_id}/ACTIVE_GOAL_STATE.md"
    state_path = project / state_rel
    state_path.parent.mkdir(parents=True, exist_ok=True)
    repo_attr = f" task_repository={task_repository}" if task_repository else ""
    state_path.write_text(
        "---\n"
        "status: active-read-only\n"
        "owner_mode: goal\n"
        'objective: "Verify foreign worktree remediation guidance."\n'
        "updated_at: 2026-01-01T00:00:00+00:00\n"
        "---\n\n"
        "# Foreign Worktree Guidance Fixture\n\n"
        "## Agent Todo\n\n"
        "- [ ] [P1] Update cross-repository target in independent worktree.\n"
        f"  <!-- loopx:todo todo_id={todo_id} status=open claimed_by={agent_id} "
        f"task_class=advancement_task action_kind=implement{repo_attr} -->\n",
        encoding="utf-8",
    )
    registry_path = project / ".loopx" / "registry.json"
    registry_path.parent.mkdir(parents=True, exist_ok=True)
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": "0.1",
                "updated_at": "2026-01-01T00:00:00+00:00",
                "common_runtime_root": str(runtime),
                "goals": [
                    {
                        "id": goal_id,
                        "domain": "workspace-guard-fixture",
                        "status": "active-read-only",
                        "repo": str(project),
                        "state_file": state_rel,
                        "adapter": {
                            "kind": "read_only_project_map_v0",
                            "status": "connected-read-only",
                        },
                        "coordination": {
                            "registered_agents": ["lead", agent_id],
                            "agent_model": "peer_v1",
                        },
                        "authority_sources": [],
                        "quota": {"compute": 1.0, "window_hours": 24, "allowed_slots": 4},
                    }
                ],
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    initialize_canonical_source_fixture(
        runtime,
        goal_id,
        state_path=state_path,
        provider="sqlite",
    )

    def run_entry(*args: str, cwd: Path) -> dict:
        proc = subprocess.run(
            [sys.executable, "-m", "loopx.entrypoint", *args],
            cwd=cwd,
            check=False,
            capture_output=True,
            text=True,
            env={**os.environ, "PYTHONPATH": str(REPO_ROOT)},
        )
        assert proc.returncode == 0, proc.stderr or proc.stdout
        return json.loads(proc.stdout)

    nav = run_entry(
        "--registry", str(registry_path),
        "--runtime-root", str(runtime),
        "--format", "json",
        "quota", "should-run",
        "--codex-app",
        "--goal-id", goal_id,
        "--agent-id", agent_id,
        "--turn-instance-id", "turn-foreign-initial-read",
        "--context-delivery", "on",
        cwd=foreign,
    )
    first_tokens = shlex.split(nav["first_read_command"])
    quota_idx = first_tokens.index("quota")
    page = run_entry("--format", "json", *first_tokens[quota_idx:], cwd=foreign)
    selections = {row["pointer"]: row["value"] for row in json.loads(page["content"])["selections"]}

    assert selections["/effective_action"] == "agent_workspace_repair"
    guard = selections["/workspace_guard"]
    assert guard["current_workspace"] == "foreign_git_worktree"
    obligation = selections["/execution_obligation"]
    primary_action = selections["/interaction_contract/agent_channel/primary_action"]
    cli_next = selections.get("/interaction_contract/cli_channel/next_cli_actions") or selections[
        "/interaction_contract/cli_channel"
    ]["next_cli_actions"]
    cli_actions = " ".join(cli_next)

    if task_repository is None:
        assert guard["repository_source"] == "goal.repo"
        assert "loopx todo update --task-repository <credential-free-git-identity>" in guard["required_action"]
        assert "--task-repository <credential-free-git-identity>" in obligation["contract_obligation"]
        assert "--task-repository <credential-free-git-identity>" in primary_action
        assert "todo update" in cli_actions
        assert "--task-repository <credential-free-git-identity>" in cli_actions
    else:
        assert guard["repository_source"] == "selected_todo.task_repository"
        assert "--task-repository" not in guard["required_action"]
        assert "--task-repository" not in obligation["contract_obligation"]
        assert "independent worktree/branch" in primary_action
        assert "--task-repository" not in cli_actions
