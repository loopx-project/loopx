"""CLI tests for same-owner lease UX and actionable conflict/CAS diagnostics."""
from __future__ import annotations

import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from canonical_authority_fixture import (
    isolate_sqlite_runtime,
    promoted_create_fixture,
)
from loopx.control_plane.coordination.local_authority import (
    read_canonical_todos_if_promoted,
)
from loopx.todos import add_goal_todo

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_cli_positive_same_owner_and_negative_foreign_and_stale_cas_diagnostics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    registry, runtime, state = promoted_create_fixture(
        tmp_path,
        provider=provider,
        handoff_mode="hard_lease",
        registered_agents=["agent-a", "agent-b"],
    )
    created = add_goal_todo(
        registry_path=registry,
        goal_id="goal-a",
        role="agent",
        agent_id="agent-a",
        text="Verify actionable lease UX",
        claimed_by="agent-a",
        task_class="advancement_task",
    )
    todo_id = created["todo_id"]
    state.unlink()

    def cli(*args: str, ok: bool = True) -> dict:
        completed = subprocess.run(
            [
                sys.executable,
                "-m",
                "loopx.cli",
                "--format",
                "json",
                "--registry",
                str(registry),
                "--runtime-root",
                str(runtime),
                *args,
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=45,
        )
        payload = json.loads(completed.stdout)
        assert (completed.returncode == 0) is ok, (payload, completed.stderr)
        return payload

    def run_next_action(command: str) -> dict:
        tokens = shlex.split(command)
        assert tokens, command
        # Replace the generic `loopx` console entry with the checkout module CLI
        # so the test executes the exact routed flags end-to-end.
        argv = [sys.executable, "-m", "loopx.cli", *tokens[1:]]
        completed = subprocess.run(
            argv, cwd=ROOT, capture_output=True, text=True, timeout=45,
        )
        assert completed.returncode == 0, completed.stdout + completed.stderr
        return json.loads(completed.stdout)

    # 1. Positive: same-owner leased Todo status update, defer/resume, and planning metadata
    acquired = cli(
        "task-lease", "acquire", "--goal-id", "goal-a", "--todo-id", todo_id,
        "--owner", "agent-a", "--idempotency-key", "exec-key-1",
    )
    lease = acquired["lease"]
    assert lease["version"] == 1

    # Administrative/planning metadata update succeeds automatically without --task-lease-* or --claim-operation-id.
    assert cli(
        "todo", "update", "--goal-id", "goal-a", "--todo-id", todo_id,
        "--agent-id", "agent-a", "--note", "Auto-handled note",
        "--priority", "P1", "--evidence", "evidence:auto",
    )["ok"] is True

    # Same-owner deferral retires the active lease atomically, and resume reopens it cleanly.
    deferred = cli(
        "todo", "update", "--goal-id", "goal-a", "--todo-id", todo_id,
        "--agent-id", "agent-a", "--status", "deferred",
        "--reason", "Waiting for upstream", "--resume-when", "resume_at:2099-01-01T00:00:00Z",
    )
    assert deferred["ok"] is True
    assert deferred["deferred_transition"]["lease_retirement"] == "released"

    resumed = cli(
        "todo", "update", "--goal-id", "goal-a", "--todo-id", todo_id,
        "--agent-id", "agent-a", "--status", "open",
        "--reason", "Upstream ready",
    )
    assert resumed["ok"] is True

    # Re-acquire an active lease for conflict/CAS tests.
    acquired2 = cli(
        "task-lease", "acquire", "--goal-id", "goal-a", "--todo-id", todo_id,
        "--owner", "agent-a", "--idempotency-key", "exec-key-2", "--expected-version", "1",
    )
    lease2 = acquired2["lease"]
    assert lease2["version"] == 2
    snapshot = read_canonical_todos_if_promoted(
        runtime_root=runtime, goal_id="goal-a", include_leases=True,
    )
    assert snapshot is not None
    current_rev = snapshot["provider_revision"]

    # 2. Negative (foreign active holder): structured state + next_action_command without leaking key
    foreign = cli(
        "todo", "update", "--goal-id", "goal-a", "--todo-id", todo_id,
        "--agent-id", "agent-b", "--note", "Foreign edit", ok=False,
    )
    assert foreign["ok"] is False
    assert foreign["error_code"] == "update_owner_mismatch"
    assert foreign["reason"]
    assert foreign["todo_id"] == todo_id
    assert foreign["current_status"] == "open"
    assert foreign["lease_owner"] == "agent-a"
    assert foreign["lease_version"] == 2
    assert foreign["lease_expires_at"] == lease2["expires_at"]
    assert foreign["provider_revision"] == current_rev
    assert "exec-key-2" not in json.dumps(foreign)
    inspected = run_next_action(foreign["next_action_command"])
    assert inspected["ok"] is True and inspected["lease"]["owner"] == "agent-a"

    # 3a. Negative (stale provider_revision CAS): returns authoritative revision + one-step retry command
    stale_rev = cli(
        "todo", "update", "--goal-id", "goal-a", "--todo-id", todo_id,
        "--agent-id", "agent-a", "--note", "Reviewed note",
        "--update-expected-provider-revision", "stale:revision",
        ok=False,
    )
    assert stale_rev["error_code"] == "provider_revision_mismatch"
    assert stale_rev["todo_id"] == todo_id
    assert stale_rev["current_status"] == "open"
    assert stale_rev["lease_owner"] == "agent-a"
    assert stale_rev["lease_version"] == 2
    assert stale_rev["lease_expires_at"] == lease2["expires_at"]
    assert stale_rev["provider_revision"] == current_rev
    assert f"--update-expected-provider-revision {current_rev}" in stale_rev["next_action_command"]
    retried = run_next_action(stale_rev["next_action_command"])
    assert retried["ok"] is True

    # 3b. Negative (stale expected_version on task-lease renew): returns authoritative version + one-step retry
    stale_renew = cli(
        "task-lease", "renew", "--goal-id", "goal-a", "--todo-id", todo_id,
        "--owner", "agent-a", "--idempotency-key", "exec-key-2",
        "--expected-version", "1", "--ttl-seconds", "900",
        ok=False,
    )
    assert stale_renew["error_code"] == "version_mismatch"
    assert stale_renew["todo_id"] == todo_id
    assert stale_renew["current_status"] == "open"
    assert stale_renew["lease_owner"] == "agent-a"
    assert stale_renew["lease_version"] == 2
    assert stale_renew["lease_expires_at"] == lease2["expires_at"]
    assert stale_renew["provider_revision"] == retried["provider_revision"]
    assert "--expected-version 2" in stale_renew["next_action_command"]
    renewed = run_next_action(stale_renew["next_action_command"])
    assert renewed["ok"] is True and renewed["lease"]["version"] == 3

    # 3c. Negative (stale --task-lease-expected-version on todo update): returns authoritative lease_version + retry
    stale_todo_cas = cli(
        "todo", "update", "--goal-id", "goal-a", "--todo-id", todo_id,
        "--agent-id", "agent-a", "--note", "With stale lease version",
        "--task-lease-idempotency-key", "exec-key-2", "--task-lease-expected-version", "2",
        ok=False,
    )
    assert stale_todo_cas["error_code"] == "version_mismatch"
    assert stale_todo_cas["lease_version"] == 3
    assert stale_todo_cas["lease_owner"] == "agent-a"
    assert "--task-lease-expected-version 3" in stale_todo_cas["next_action_command"]
    retried_todo_cas = run_next_action(stale_todo_cas["next_action_command"])
    assert retried_todo_cas["ok"] is True

    # 4. Negative (leased status transition missing --reason): returns actionable one-step next_action_command
    missing_reason = cli(
        "todo", "update", "--goal-id", "goal-a", "--todo-id", todo_id,
        "--agent-id", "agent-a", "--status", "deferred",
        "--resume-when", "resume_at:2099-01-01T00:00:00Z",
        "--task-lease-idempotency-key", "exec-key-2", "--task-lease-expected-version", "3",
        ok=False,
    )
    assert missing_reason["error_code"] == "update_lease_status_transition_unsupported"
    assert missing_reason["lease_version"] == 3
    assert "--status deferred" in missing_reason["next_action_command"]
    assert "--reason" in missing_reason["next_action_command"]
