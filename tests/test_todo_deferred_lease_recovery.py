"""Public CLI: resume a wait before acquiring execution, without rewriting history."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

from control_plane.canonical_authority_fixture import initialize_canonical_authority, isolate_sqlite_runtime
from loopx.control_plane.coordination.local_authority import read_canonical_todos_if_promoted
from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
from loopx.control_plane.todos.markdown import render_todo_markdown


def _invoke_loopx_entrypoint(argv: list[str]) -> tuple[int, str, str]:
    from loopx.entrypoint import main as entrypoint_main

    stdout_buffer, stderr_buffer = io.StringIO(), io.StringIO()
    with redirect_stdout(stdout_buffer), redirect_stderr(stderr_buffer):
        try:
            raw_code: object = entrypoint_main(argv)
        except SystemExit as exc:
            raw_code = exc.code
    if raw_code is None:
        returncode = 0
    elif isinstance(raw_code, int):
        returncode = raw_code
    else:
        if raw_code:
            stderr_buffer.write(f"{raw_code}\n")
        returncode = 1
    return returncode, stdout_buffer.getvalue(), stderr_buffer.getvalue()


def fixture(tmp_path: Path, monkeypatch, provider: str, lease_state: str | None, *, mode="hard_lease", **fields):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    runtime = tmp_path / "runtime"
    state = tmp_path / "ACTIVE_GOAL_STATE.md"
    state.write_text("# Synthetic display\n", encoding="utf-8")
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"schema_version": 1, "common_runtime_root": str(runtime), "goals": [{
        "id": "goal-recovery", "repo": str(tmp_path), "state_file": state.name,
        "coordination": {"registered_agents": ["agent-a", "agent-b"]},
    }]}), encoding="utf-8")
    todo = {"schema_version": "todo_item_v0", "source_section": "Agent Todo", "index": 1,
        "todo_id": "todo_recovery", "text": "Original acceptance", "role": "agent", "status": "deferred",
        "done": True, "archive_state": "active", "priority": "P2", "task_class": "advancement_task",
        "completion_validation_required": True, "claimed_by": "agent-a",
        "resume_when": "resume_at:2020-01-01T00:00:00Z", **fields}
    if todo.get("claimed_by") is None:
        todo.pop("claimed_by", None)
    projection = build_todo_runtime_shadow_projection(goal_id="goal-recovery", handoff_mode=mode, todos=[todo])
    if lease_state is not None:
        projection["leases"] = [{"schema_version": "task_lease_v0", "goal_id": "goal-recovery",
            "todo_id": "todo_recovery", "owner": "agent-a", "idempotency_key": "old-execution",
            "status": "released" if lease_state == "released" else "active", "version": 5, "lease_epoch": 3,
            "expires_at": "2099-01-01T00:00:00Z" if lease_state == "active" else "2020-01-01T00:00:00Z",
            "write_scopes": []}]
    initialize_canonical_authority(runtime, "goal-recovery", projection, state_path=state, provider=provider)
    state.unlink()

    def cli(*args: str, ok: bool = True, via_subprocess: bool = False):
        argv = ["--format", "json", "--registry", str(registry), "--runtime-root", str(runtime),
                *args, "--goal-id", "goal-recovery", "--todo-id", "todo_recovery"]
        if via_subprocess:
            completed = subprocess.run([sys.executable, "-m", "loopx.cli", *argv],
                capture_output=True, text=True, timeout=45)
            returncode, stdout, stderr = completed.returncode, completed.stdout, completed.stderr
        else:
            returncode, stdout, stderr = _invoke_loopx_entrypoint(argv)
        result = json.loads(stdout)
        assert (returncode == 0) is ok, (result, stderr)
        return result

    def snapshot():
        result = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="goal-recovery")
        assert result is not None
        lease = cli("task-lease", "inspect")["lease"]
        result["leases"] = [] if lease is None else [lease]
        return result

    return cli, snapshot


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("mode,lease_state", [
    ("hard_lease", None), ("hard_lease", "released"), ("hard_lease", "expired"),
    ("hard_lease", "active"), ("legacy", "released"),
    ("soft_claim", "released"), ("soft_claim", "expired"),
])
def test_deferred_owner_resume_commits_context_without_execution_grant(tmp_path, monkeypatch, provider, mode, lease_state):
    cli, snapshot = fixture(tmp_path, monkeypatch, provider, lease_state, mode=mode)
    before = snapshot()
    # A fresh lease cannot be acquired while this Todo remains deferred.
    if mode != "soft_claim":
        acquire = cli("task-lease", "acquire", "--owner", "agent-a", "--idempotency-key", "premature", ok=False)
        assert acquire["error_code"] == "todo_not_open"
        assert snapshot() == before
    bundled = ("todo", "update", "--agent-id", "agent-a", "--status", "open",
        "--clear-resume-when", "--note", "Reviewed note", "--evidence", "artifact:reviewed")
    if mode == "legacy":
        # Retirement permits historical inspection/release, not administrative
        # resume. This also pins the inherited legacy diagnostic case.
        for dry in [("--dry-run",), ()]:
            rejected = cli(*bundled, *dry, ok=False)
            assert rejected["error_code"] == "handoff_mode_retired"
            assert "retry" not in rejected.get("recovery", {})
            assert "acquire" not in rejected.get("recovery", {})
            assert snapshot() == before
        inspected = cli("task-lease", "inspect")
        assert inspected["active"] is False
        assert inspected["lease"] == before["leases"][0]
        for proof in [("--task-lease-idempotency-key", "old-execution"),
            ("--task-lease-idempotency-key", "old-execution", "--task-lease-expected-version", "5")]:
            assert cli(*bundled, *proof, ok=False)["error_code"] == "handoff_mode_retired"
            assert snapshot() == before
        return
    # A stale or partial execution proof cannot become administrative authority.
    for proof in [("--task-lease-idempotency-key", "old-execution"),
        ("--task-lease-idempotency-key", "old-execution", "--task-lease-expected-version", "5")]:
        stale = cli(*bundled, *proof, ok=False)
        assert stale["error_code"] == "deferred_resume_execution_proof_not_allowed"
        assert "retry" not in stale.get("recovery", {})
        assert snapshot() == before
    reopen = (*bundled, "--reason", "Reviewed wait; original acceptance remains", "--update-operation-id", "resume-once",
        "--update-expected-provider-revision", before["provider_revision"])
    if lease_state == "active":
        for dry in [("--dry-run",), ()]:
            rejected = cli(*reopen, *dry, ok=False)
            assert rejected["error_code"] == "deferred_resume_active_lease"
            recovery = rejected["recovery"]
            assert recovery["execution_authority_granted"] is False
            assert "retry" not in recovery and "acquire" not in recovery
            assert snapshot() == before
        return
    representative_subprocess = mode == "hard_lease" and lease_state == "released"
    assert cli(*reopen, "--dry-run")["status"] == "planned"
    assert snapshot() == before
    result = cli(*reopen, via_subprocess=representative_subprocess)
    assert result["deferred_resume_transition"]["execution_authority_granted"] is False
    opened = snapshot()
    task = opened["todos"][0]
    assert task["status"] == "open" and not task["done"] and "resume_when" not in task
    assert task["note"] == "Reviewed note" and task["evidence"] == "artifact:reviewed"
    for field in ("text", "claimed_by", "priority", "task_class", "completion_validation_required"):
        assert task[field] == before["todos"][0][field]
    if lease_state is not None:
        assert opened["leases"][0]["status"] == "released"
        assert opened["leases"][0]["version"] == 5
        assert opened["leases"][0]["lease_epoch"] == 3
        assert opened["leases"][0]["idempotency_key"] == "old-execution"
    else:
        assert opened["leases"] == []
    assert cli("task-lease", "inspect")["active"] is False
    assert cli(*reopen)["status"] == "replayed"
    assert snapshot() == opened
    stale_revision = cli("todo", "update", "--agent-id", "agent-a", "--note", "Unreviewed overwrite",
        "--update-operation-id", "stale-copy", "--update-expected-provider-revision", before["provider_revision"], ok=False)
    assert stale_revision["reason_code"] == "provider_revision_mismatch"
    assert snapshot() == opened
    if mode == "soft_claim":
        assert cli("todo", "update", "--agent-id", "agent-a", "--note", "Updated copy")["ok"]
        edited = snapshot()
        assert edited["todos"][0]["note"] == "Updated copy"
        assert edited["leases"] == opened["leases"]
        cli("todo", "update", "--agent-id", "agent-a", "--evidence", "artifact:reviewed", ok=False)
        assert snapshot() == edited
        return
    # Ordinary owner copy is administrative; it cannot mint a lease or epoch.
    assert cli("todo", "update", "--agent-id", "agent-a", "--note", "Updated copy",
        "--evidence", "artifact:updated")["ok"]
    edited = snapshot()
    assert edited["todos"][0]["note"] == "Updated copy"
    assert edited["todos"][0]["evidence"] == "artifact:updated"
    assert edited["leases"] == opened["leases"]
    assert cli("task-lease", "inspect")["active"] is False
    # Actual execution still obtains a new generation through its own owner.
    lease = cli("task-lease", "acquire", "--owner", "agent-a", "--idempotency-key", "fresh-execution",
        "--expected-version", "0" if lease_state is None else "5",
        via_subprocess=representative_subprocess)["lease"]
    assert lease["lease_epoch"] == (1 if lease_state is None else 4)
    proof = ("--task-lease-idempotency-key", "fresh-execution", "--task-lease-expected-version", str(lease["version"]))
    assert cli("todo", "update", "--agent-id", "agent-a", "--note", "Reviewed note",
        "--evidence", "artifact:reviewed", *proof, via_subprocess=representative_subprocess)["ok"]
    assert snapshot()["todos"][0]["note"] == "Reviewed note"
    cli("task-lease", "release", "--owner", "agent-a", "--idempotency-key", "fresh-execution",
        "--expected-version", str(lease["version"]), via_subprocess=representative_subprocess)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("fields,actor,code", [
    ({}, "agent-b", "update_owner_mismatch"), ({}, "unknown", "actor_not_registered"),
    ({"excluded_agents": ["agent-a"]}, "agent-a", "actor_excluded"),
    ({"bound_agent": "agent-b"}, "agent-a", "bound_agent_mismatch"),
])
def test_deferred_recovery_does_not_relax_actor_admission(tmp_path, monkeypatch, provider, fields, actor, code):
    cli, snapshot = fixture(tmp_path, monkeypatch, provider, "released", **fields)
    before = snapshot()
    for extra in [("--note", "Bundled"), ()]:
        rejected = cli("todo", "update", "--agent-id", actor, "--status", "open", "--clear-resume-when",
            "--reason", "Reviewed wait", *extra, ok=False)
        assert rejected["error_code"] == code
        if code == "actor_not_registered":
            assert "recovery" not in rejected
        else:
            recovery = rejected["recovery"]
            assert recovery["action"] == "reconcile_lease_owner"
            assert recovery["todo_status"] == "deferred" and recovery["claimed_by"] == "agent-a"
            assert recovery["execution_authority_granted"] is False
            assert "retry" not in recovery and "acquire" not in recovery
            inspect = recovery["inspect"]["cli_args"]
            assert f"--registry={tmp_path / 'registry.json'}" in inspect
            assert f"--runtime-root={tmp_path / 'runtime'}" in inspect
            assert inspect[-6:] == ["todo", "list", "--goal-id", "goal-recovery",
                "--todo-id", "todo_recovery"]
            assert "todo list" in render_todo_markdown(rejected)
            assert cli(*inspect)["todo"]["status"] == "deferred"
        assert snapshot() == before
