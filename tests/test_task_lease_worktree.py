"""Real sibling Git worktrees and the public lease CLI on both canonical providers."""
import json
import subprocess
import sys
from pathlib import Path

import pytest
from control_plane.canonical_authority_fixture import (
    initialize_canonical_authority,
    managed_module_sqlite_runtime,
)
from loopx.cli import main as cli_main
from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
from loopx.control_plane.coordination.local_authority import read_canonical_todos_if_promoted


@pytest.fixture(autouse=True, scope="module")
def _module_sqlite_runtime(tmp_path_factory: pytest.TempPathFactory):
    with managed_module_sqlite_runtime(tmp_path_factory, prefix="task-lease-worktree-"):
        yield


@pytest.mark.skipif(sys.platform not in {"darwin", "linux"}, reason="worktree lease fixture requires symlinks; Windows needs Developer Mode")
@pytest.mark.parametrize("provider,origin,repository", [
    ("file", "https://github.com/example/project.git", "git:github.com/example/project"),
    ("sqlite", "https://github.com/example/project.git", "git:github.com/example/project"),
    ("sqlite", "ssh://git@github.com:22/example/project.git", "git:github.com/example/project"),
    ("file", "git://github.com:9418/example/project.git", "git:github.com/example/project"),
    ("sqlite", "ssh://git@github.com:2222/example/project.git", "git:github.com:2222/example/project"),
])
def test_worktree_scope_admission_and_replay(tmp_path, monkeypatch, capsys, provider, origin, repository):
    project = tmp_path / "repo"
    project.mkdir()

    def git(*args):
        return subprocess.run(["git", "-C", str(project), *args], capture_output=True, text=True, check=True).stdout.strip()

    git("init")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.com", "commit", "--allow-empty", "-m", "fixture")
    git("remote", "add", "origin", origin)
    a, b = tmp_path / "a", tmp_path / "b"
    git("worktree", "add", "-b", "a", str(a))
    git("worktree", "add", "-b", "b", str(b))
    alias = tmp_path / "alias"
    alias.symlink_to(a, target_is_directory=True)
    runtime, state, registry = tmp_path / "runtime", tmp_path / "state.md", tmp_path / "registry.json"
    goal = "worktree-admission"
    state.write_text("# Worktree admission\n\n## Agent Todo\n")
    registry.write_text(json.dumps({"common_runtime_root": str(runtime), "goals": [{
        "id": goal, "repo": str(project), "state_file": str(state),
        "coordination": {"registered_agents": ["agent-a", "agent-b"]},
    }]}))
    projection = build_todo_runtime_shadow_projection(goal_id=goal, handoff_mode="hard_lease", leases=[], todos=[{
        "schema_version": "todo_item_v0", "todo_id": f"todo_worktree_{key}", "role": "agent", "status": "open", "done": False,
        "text": "Isolated code editing", "archive_state": "active", "source_section": "Agent Todo", "index": i,
        "task_class": "advancement_task", "claimed_by": owner, "task_repository": repository,
    } for i, (key, owner) in enumerate([("a", "agent-a"), ("b", "agent-b"), ("c", "agent-b"), ("d", "agent-b"), ("e", "agent-b")], 1)])
    initialize_canonical_authority(runtime, goal, projection, state_path=state, provider=provider)
    state.unlink()

    def cli(action, key, *args, expected=0):
        rc = cli_main(["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
                       "task-lease", action, "--goal-id", goal, "--todo-id", f"todo_worktree_{key}", *args])
        output = capsys.readouterr().out
        assert rc == expected, output
        return json.loads(output)

    def acquire(key, path, expected=0, scope="src/**"):
        return cli("acquire", key, "--owner", "agent-a" if key == "a" else "agent-b",
                   "--idempotency-key", f"edit-{key}", "--ttl-seconds", "600", "--write-scope", scope,
                   *(["--write-worktree", str(path)] if path else []), expected=expected)

    invalid = acquire("a", project, expected=1)
    assert invalid["error_code"] == "invalid_worktree_lease_request"
    (a / "src").symlink_to(project, target_is_directory=True)
    assert acquire("a", a, expected=1)["error_code"] == "invalid_worktree_lease_request"
    (a / "src").unlink()
    # Ignore rules do not establish physical isolation. Check both an ignored
    # scope root and an ignored ancestor of an exact, not-yet-created file.
    (a / ".gitignore").write_text("src\noutside\n")
    (a / "src").symlink_to(project, target_is_directory=True)
    assert acquire("a", a, expected=1)["error_code"] == "invalid_worktree_lease_request"
    (a / "src").unlink()
    (a / "src").mkdir()
    # A regular file can still share bytes with another checkout via a hardlink.
    # Reject before creating a lease, including when Git ignores the scope.
    shared_source = b / "shared.ts"
    shared_source.write_text("original\n")
    shared_edit = a / "src" / "main.ts"
    shared_edit.hardlink_to(shared_source)
    assert acquire("a", a, expected=1)["error_code"] == "invalid_worktree_lease_request"
    shared_edit.unlink()
    shared_edit.write_text(shared_source.read_text())
    (a / "src" / "redirect").symlink_to(project, target_is_directory=True)
    assert acquire("a", a, expected=1, scope="src/redirect/new.ts")["error_code"] == "invalid_worktree_lease_request"
    (a / "src" / "redirect").unlink()
    (a / "src" / "redirect").symlink_to(tmp_path / "missing", target_is_directory=True)
    assert acquire("a", a, expected=1)["error_code"] == "invalid_worktree_lease_request"
    (a / "src" / "redirect").unlink()
    # An unrelated ignored link must not prevent a narrow code-edit lease.
    (a / "outside").symlink_to(project, target_is_directory=True)
    legacy = acquire("d", None)
    assert "write_workspace" not in legacy["lease"]
    monkeypatch.chdir(a)
    git("remote", "set-url", "origin", "ssh://git@github.com:2223/example/project.git")
    assert acquire("a", a, expected=1)["error_code"] == "lease_workspace_repository_mismatch"
    git("remote", "set-url", "origin", origin)
    first = acquire("a", Path("."))
    assert first["source_authority"] == provider + "_v0"
    assert "write_workspace" in first["lease"]
    assert first["lease"]["write_repository"] == repository
    assert first["lease"]["write_workspace"]["repository"] == repository
    assert "integration_overlap_advisories" not in first
    assert cli("inspect", "d")["lease"] == legacy["lease"]
    assert str(tmp_path) not in json.dumps(first["lease"])
    conflict = acquire("c", alias, expected=1)
    assert conflict["error_code"] == "workspace_lease_conflict"
    assert conflict["conflicts"][0]["owner"] == "agent-a"
    assert "--write-worktree" in conflict["recommended_action"]
    assert acquire("e", None)["acquired"] is True
    second = acquire("b", Path("../b"))
    assert "integration_overlap_advisories" not in second
    assert second["lease"]["write_workspace"] != first["lease"]["write_workspace"]
    replay = acquire("a", alias)
    assert replay["original_receipt"] == first["original_receipt"]
    changed = acquire("a", b, expected=1)
    assert changed["ok"] is False
    assert acquire("a", a)["original_receipt"] == first["original_receipt"]
    renewal = cli("renew", "a", "--owner", "agent-a", "--idempotency-key", "edit-a", "--expected-version", "1", "--ttl-seconds", "900")
    assert renewal["lease"]["write_workspace"] == first["lease"]["write_workspace"]
    assert acquire("a", a)["lease"]["version"] == 2
    assert cli("inspect", "a")["lease"] == renewal["lease"]
    released = cli("release", "a", "--owner", "agent-a", "--idempotency-key", "edit-a", "--expected-version", "2")
    assert released["released"]
    assert cli("inspect", "d")["lease"] == legacy["lease"]
    assert not state.exists()


@pytest.mark.skipif(sys.platform not in {"darwin", "linux"}, reason="worktree fixture requires symlinks")
@pytest.mark.parametrize("provider,large_peer_scope", [
    pytest.param("file", False, id="file-small-scope"),
    pytest.param("sqlite", True, id="sqlite-large-scope"),
])
def test_ordinary_claim_uses_its_independent_worktree(tmp_path, monkeypatch, capsys, provider, large_peer_scope):
    """Normal claims admit sibling edits without weakening physical collisions."""
    import os

    monkeypatch.setenv("PATH", f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}")
    project = tmp_path / "repo"
    project.mkdir()

    def git(*args):
        return subprocess.run(["git", "-C", str(project), *args], capture_output=True, text=True, check=True).stdout.strip()

    git("init")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.com", "commit", "--allow-empty", "-m", "fixture")
    git("remote", "add", "origin", "https://github.com/example/project.git")
    a, b = tmp_path / "a", tmp_path / "b"
    git("worktree", "add", "-b", "a", str(a))
    git("worktree", "add", "-b", "b", str(b))
    alias = tmp_path / "alias"
    alias.symlink_to(a, target_is_directory=True)
    runtime, state, registry = tmp_path / "runtime", tmp_path / "state.md", tmp_path / "registry.json"
    goal = "ordinary-worktree-claim"
    state.write_text("# Ordinary claim\n\n## Agent Todo\n")
    registry.write_text(json.dumps({"common_runtime_root": str(runtime), "goals": [{
        "id": goal, "repo": str(project), "state_file": str(state),
        "coordination": {"registered_agents": ["agent-a", "agent-b"]},
    }]}))
    peer_scopes = ["src/**"]
    if large_peer_scope:
        peer_scopes.extend(f"tests/fixtures/peer-scope/module_{i:03}.py" for i in range(92))
    projection = build_todo_runtime_shadow_projection(goal_id=goal, handoff_mode="hard_lease", leases=[], todos=[{
        "schema_version": "todo_item_v0", "todo_id": f"todo_ordinary_{key}", "role": "agent", "status": "open", "done": False,
        "text": "Edit isolated source", "archive_state": "active", "source_section": "Agent Todo", "index": i,
        "task_class": "advancement_task", "task_domain": "code", "task_repository": "git:github.com/example/project",
        "required_write_scopes": peer_scopes if key == "a" else ["src/**"],
    } for i, key in enumerate(("a", "b"), 1)])
    initialize_canonical_authority(runtime, goal, projection, state_path=state, provider=provider)

    def cli(command, key, *args, expected=0):
        rc = cli_main(["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
                       *command, "--goal-id", goal, "--todo-id", f"todo_ordinary_{key}", *args])
        output = capsys.readouterr().out
        assert rc == expected, output
        return json.loads(output)

    def claim(key, operation, *options, expected=0):
        return cli(["todo", "claim"], key, "--agent-id", f"agent-{key}", "--claimed-by", f"agent-{key}",
                   "--claim-operation-id", operation, *options, expected=expected)

    monkeypatch.chdir(a)
    assert claim("a", "claim-a")["execution_managed"]
    first = cli(["task-lease", "inspect"], "a")["lease"]
    monkeypatch.chdir(alias)
    assert claim("b", "same-checkout", expected=1)["ok"] is False
    assert not cli(["task-lease", "inspect"], "b")["active"]
    monkeypatch.chdir(b)
    (b / "src").symlink_to(a, target_is_directory=True)
    assert claim("b", "redirected-scope", expected=1)["ok"] is False
    (b / "src").unlink()
    git("remote", "set-url", "origin", "https://github.com/example/other.git")
    assert claim("b", "wrong-repository", expected=1)["ok"] is False
    git("remote", "set-url", "origin", "https://github.com/example/project.git")
    (b / "src").mkdir()
    shared_source = a / "shared.ts"
    shared_source.write_text("export const value = 1;\n")
    shared_edit = b / "src" / "shared.ts"
    shared_edit.hardlink_to(shared_source)
    assert claim("b", "hardlink-claim", expected=1)["ok"] is False
    assert not cli(["task-lease", "inspect"], "b")["active"]
    assert cli(["todo", "list"], "b")["todo"].get("claimed_by") != "agent-b"
    shared_edit.unlink()
    shared_edit.write_text(shared_source.read_text())
    (b / "nested").mkdir()
    monkeypatch.chdir(b / "nested")
    if large_peer_scope:
        preview = claim("b", "preview-b", "--thin", "--dry-run")
        assert "integration_overlap_advisories" not in preview
        assert "integration_overlap_detail_command" not in preview
    accepted = claim("b", "claim-b", "--thin")
    assert accepted["execution_managed"]
    assert "integration_overlap_advisories" not in accepted
    assert "integration_overlap_detail_command" not in accepted
    second = cli(["task-lease", "inspect"], "b")["lease"]
    assert "write_workspace" in first
    assert first["write_workspace"] != second["write_workspace"]
    assert second["write_scopes"] == []
    assert str(tmp_path) not in json.dumps(second)
    assert cli(["todo", "list"], "b")["todo"]["claimed_by"] == "agent-b"
    replay = claim("b", "claim-b")
    assert replay["status"] == "replayed"
    assert "integration_overlap_advisories" not in replay
    assert cli(["task-lease", "inspect"], "b")["lease"] == second
    released = cli(["task-lease", "release"], "b", "--owner", "agent-b",
        "--idempotency-key", second["idempotency_key"], "--expected-version", str(second["version"]))
    assert released["released"]
    assert claim("b", "claim-b", expected=1)["ok"] is False
    assert not cli(["task-lease", "inspect"], "b")["active"]

    # A native Turn must check the actor's checkout, even when its daemon
    # happens to run in the directory of the original preparation claim.
    from types import SimpleNamespace
    from loopx.capabilities.native_chat.steward_commands import NativeStewardCommandError, acquire_steward_task_lease

    controller = SimpleNamespace(registry_path=registry, coordination_runtime_root=runtime)

    def adopt(workspace, claim_args=None):
        request = {
            "actor": {"goal_id": goal, "agent_id": "agent-a", "workspace_path": workspace},
            "todo_id": "todo_ordinary_a", "turn_instance_id": "turn-managed",
        }
        return acquire_steward_task_lease(
            controller, request, "managed", recovery=False, admission_retry=False, claim_args=claim_args,
        )

    monkeypatch.chdir(a)
    for claim_args in (None, ["todo", "claim"]):
        with pytest.raises(NativeStewardCommandError) as refused:
            adopt(str(b), claim_args)
        assert refused.value.payload["error_code"] == "lease_workspace_divergence"
        assert cli(["task-lease", "inspect"], "a")["lease"] == first
    with pytest.raises(ValueError):
        adopt(None)
    assert cli(["task-lease", "inspect"], "a")["lease"] == first

    monkeypatch.chdir(b)
    execution = adopt(str(alias))
    assert execution["write_workspace"] == first["write_workspace"]
    assert execution["lease_epoch"] == first["lease_epoch"] + 1
    assert execution["idempotency_key"] == "turn-managed"
    assert cli(["task-lease", "inspect"], "a")["lease"] == execution
    _check_leased_handoff(cli, execution, alias, b, tmp_path)


def _check_leased_handoff(cli, lease, alias, sibling, tmp_path):
    """A context receipt follows the Agent. Execution stays in the original worktree."""
    proof = ["--task-lease-idempotency-key", lease["idempotency_key"],
             "--task-lease-expected-version", str(lease["version"])]

    def handoff(action, workspace, *args, session="receiver"):
        return cli(["handoff", action], "a", "--agent-id", "agent-a", "--session-id", session,
                   "--workspace", str(workspace), *args)

    revision = handoff("inspect", alias)["provider_revision"]
    context = tmp_path / "context.json"
    context.write_text(json.dumps({"work_summary": "Continue the edit", "approaches_tried": [
        {"approach": "First attempt", "outcome": "failed", "reason": "Test failed"}]}))
    assert handoff("prepare", alias, *proof, "--operation-id", "prepare-context",
                   "--expected-revision", revision, "--from-context", str(context), session="source")["ok"]
    unproven = handoff("inspect", sibling)
    assert unproven["preview"]["next_action"] == "inspect_with_proof"
    assert "workspace_matches" not in unproven["availability"]
    assert "workspace_matches" not in unproven["preview"]
    stale = handoff("inspect", alias, *proof[:-1], str(lease["version"] + 1))
    assert not stale["can_adopt"] and "workspace_matches" not in stale["preview"]
    assert "workspace_matches" not in stale["availability"]
    unknown = handoff("inspect", tmp_path, *proof)
    assert unknown["availability"]["workspace_matches"] is False
    assert unknown["preview"]["next_action"] == "resolve_execution"

    # Both Git roots exist and share an origin. The process is in the sibling.
    other = handoff("inspect", sibling, *proof)
    assert other["can_adopt"] and other["availability"]["ready"]
    assert other["availability"]["workspace_matches"] is False
    assert other["preview"]["workspace_matches"] is False
    assert other["preview"]["next_action"] == "resolve_execution"
    assert other["preview"]["failed_attempt_count"] == 1
    assert "original worktree" in other["next_step"]
    assert str(tmp_path) not in json.dumps(other)
    assert lease["idempotency_key"] not in json.dumps(other)

    request = [*proof, "--operation-id", "receive-context", "--expected-revision", other["provider_revision"]]
    adopted = handoff("adopt", sibling, *request)
    assert adopted["ok"] and adopted["current_authority_verified"]
    assert adopted["availability"]["workspace_matches"] is False
    assert adopted["adoption"]["changed"] is False
    # Local observations are fresh even when the receipt was already sealed.
    replay = handoff("adopt", alias, *request)
    assert replay["ok"] and replay["availability"]["workspace_matches"] is True
    assert handoff("inspect", alias, *proof)["preview"]["next_action"] == "review_adoption"
    assert cli(["task-lease", "inspect"], "a")["lease"] == lease


@pytest.mark.skipif(sys.platform not in {"darwin", "linux"}, reason="independent worktree fixture requires POSIX Git")
@pytest.mark.parametrize("provider,command", [("file", "update"), ("sqlite", "complete")])
def test_expired_claim_recovery_reuses_current_worktree_admission(tmp_path, monkeypatch, capsys, provider, command):
    """Expiry advice and ordinary claims must make the same isolation decision."""
    project = tmp_path / "repo"
    project.mkdir()

    def git(*args):
        return subprocess.run(["git", "-C", str(project), *args], capture_output=True, text=True, check=True)

    git("init")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.com", "commit", "--allow-empty", "-m", "fixture")
    git("remote", "add", "origin", "https://github.com/example/project.git")
    a, b = tmp_path / "a", tmp_path / "b"
    git("worktree", "add", "-b", "a", str(a))
    git("worktree", "add", "-b", "b", str(b))
    runtime, state, registry = tmp_path / "runtime", tmp_path / "state.md", tmp_path / "registry.json"
    goal = "expired-worktree-claim"
    state.write_text("# Expired worktree claim\n\n## Agent Todo\n")
    registry.write_text(json.dumps({"common_runtime_root": str(runtime), "goals": [{
        "id": goal, "repo": str(project), "state_file": str(state),
        "coordination": {"registered_agents": ["agent-a", "agent-b"]},
    }]}))
    projection = build_todo_runtime_shadow_projection(goal_id=goal, handoff_mode="hard_lease", leases=[], todos=[{
        "schema_version": "todo_item_v0", "todo_id": f"todo_expiry_{key}", "role": "agent", "status": "open", "done": False,
        "text": "Edit isolated source", "archive_state": "active", "source_section": "Agent Todo", "index": i,
        "task_class": "advancement_task", "task_domain": "code", "task_repository": "git:github.com/example/project",
        "required_write_scopes": ["src/**"],
    } for i, key in enumerate(("a", "b"), 1)])
    initialize_canonical_authority(runtime, goal, projection, state_path=state, provider=provider)
    prefix = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json"]

    def run(arguments, *, expected=0, route=True):
        rc = cli_main([*(prefix if route else []), *arguments])
        output = capsys.readouterr().out
        assert rc == expected, output
        return json.loads(output)

    def claim(key, operation, *, preview=False, expected=0):
        return run(["todo", "claim", "--goal-id", goal, "--todo-id", f"todo_expiry_{key}",
            "--agent-id", f"agent-{key}", "--claimed-by", f"agent-{key}", "--claim-operation-id", operation,
            *(["--dry-run"] if preview else [])], expected=expected)

    def snapshot():
        return read_canonical_todos_if_promoted(runtime_root=runtime, goal_id=goal, include_leases=True)

    monkeypatch.chdir(a)
    # Only the accepted operation's clock is synthetic. Git observation, the
    # managed claim, its receipt and both provider transactions remain real.
    with monkeypatch.context() as clock:
        clock.setattr("loopx.control_plane.coordination.local_authority.now_local_iso", lambda *, timespec: "2001-01-01T00:00:00Z")
        assert claim("a", "expired-original")["execution_managed"]
    monkeypatch.chdir(b)
    assert claim("b", "peer-current")["execution_managed"]
    original = snapshot()
    peer = next(lease for lease in original["leases"] if lease["todo_id"] == "todo_expiry_b")
    extra = ["--update-operation-id", "expired-writeback", "--note", "Reviewed progress"] if command == "update" else [
        "--evidence", "evidence:validated-source"]
    attempt = ["todo", command, "--goal-id", goal, "--todo-id", "todo_expiry_a", "--agent-id", "agent-a",
        "--claim-operation-id", "expired-original", *extra]

    # An independent marker cannot make the peer's physical checkout ours.
    refused = run(attempt, expected=1)
    assert refused["recovery"]["action"] == "resolve_acquire_rejection"
    assert refused["recovery"]["reason_code"] == "invalid_coordination_task_lease"
    assert "claim" not in refused["recovery"]
    assert claim("a", "same-checkout-preview", preview=True, expected=1)["ok"] is False
    assert snapshot() == original

    monkeypatch.chdir(a)
    (a / "src").mkdir()
    shared_source = b / "shared.ts"
    shared_source.write_text("export const value = 1;\n")
    shared_edit = a / "src" / "shared.ts"
    shared_edit.hardlink_to(shared_source)
    refused = run(attempt, expected=1)
    assert refused["recovery"]["action"] == "resolve_acquire_rejection"
    assert "claim" not in refused["recovery"]
    assert claim("a", "hardlink-preview", preview=True, expected=1)["ok"] is False
    assert snapshot() == original, "hardlink rejection must preserve both claims and leases"
    shared_edit.unlink()
    shared_edit.write_text(shared_source.read_text())
    ordinary_preview = claim("a", "independent-preview", preview=True)
    assert ordinary_preview["status"] == "planned"
    assert "integration_overlap_advisories" not in ordinary_preview
    refused = run(attempt, expected=1)
    assert refused["error_code"] == "claim_execution_unavailable"
    assert snapshot() == original, "recovery previews cannot acquire or renew either execution"
    recovery = refused["recovery"]
    assert recovery["action"] == "claim_task", recovery
    assert recovery["execution_authority_granted"] is False
    prepared = run([*recovery["claim"]["cli_args"], "--claim-operation-id", "explicit-recovery"], route=False)
    assert prepared["execution_managed"]
    assert "integration_overlap_advisories" not in prepared
    assert run(attempt, expected=1)["recovery"]["action"] == "reconcile_lease_owner"
    retry = [prepared["claim_operation_id"] if arg == "expired-original" else arg for arg in attempt]
    assert run(retry)["ok"]
    readback = snapshot()
    assert next(lease for lease in readback["leases"] if lease["todo_id"] == "todo_expiry_b") == peer
