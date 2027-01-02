"""CLI tests for same-owner lease UX and actionable conflict/CAS diagnostics."""
from __future__ import annotations

from functools import partial
import json
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from canonical_authority_fixture import (
    managed_module_sqlite_runtime,
    promoted_create_fixture,
)
from loopx.control_plane.coordination.local_authority import (
    read_canonical_todos_if_promoted,
)
from loopx.todos import add_goal_todo


@pytest.fixture(autouse=True, scope="module")
def _module_sqlite_runtime(tmp_path_factory):
    with managed_module_sqlite_runtime(tmp_path_factory, prefix="lease-conf-diag-rt-"):
        yield

ROOT = Path(__file__).resolve().parents[2]


def _run_cli(*args: str, ok: bool = True) -> dict[str, Any]:
    completed = subprocess.run(
        [sys.executable, "-m", "loopx.cli", *args], cwd=ROOT,
        capture_output=True, text=True, timeout=45,
    )
    payload = json.loads(completed.stdout)
    assert isinstance(payload, dict)
    assert (completed.returncode == 0) is ok, (payload, completed.stderr)
    return payload


def run_next_action(command: str) -> dict[str, Any]:
    # Exercise the routed action verbatim through the checkout's CLI.
    program, *args = shlex.split(command)
    assert program == "loopx"
    return _run_cli(*args)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_cli_positive_same_owner_and_negative_foreign_and_stale_cas_diagnostics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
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

    cli = partial(
        _run_cli, "--format", "json", "--registry", str(registry), "--runtime-root", str(runtime),
    )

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

    # A second user of the same lease changes the priority after the first read.
    # Executing recovery verbatim must leave that newer decision intact.
    prior_rev = current_rev
    newer = cli(
        "todo", "update", "--goal-id", "goal-a", "--todo-id", todo_id,
        "--agent-id", "agent-a", "--priority", "P0",
        "--update-expected-provider-revision", prior_rev,
    )
    current_rev = newer["provider_revision"]
    assert current_rev != prior_rev
    stale_rev = cli(
        "todo", "update", "--goal-id", "goal-a", "--todo-id", todo_id,
        "--agent-id", "agent-a", "--priority", "P2",
        "--update-expected-provider-revision", prior_rev,
        ok=False,
    )
    assert stale_rev["error_code"] == "provider_revision_mismatch"
    assert stale_rev["todo_id"] == todo_id
    assert stale_rev["current_status"] == "open"
    assert stale_rev["lease_owner"] == "agent-a"
    assert stale_rev["lease_version"] == 2
    assert stale_rev["lease_expires_at"] == lease2["expires_at"]
    assert stale_rev["provider_revision"] == current_rev
    inspected_todo = run_next_action(stale_rev["next_action_command"])
    assert inspected_todo["ok"] is True
    fresh = cli("todo", "list", "--goal-id", "goal-a", "--todo-id", todo_id)
    assert fresh["todo"]["priority"] == "P0"
    assert inspected_todo["todo"] == fresh["todo"]
    assert fresh["authority_read"]["provider_revision"] == current_rev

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
    assert stale_renew["provider_revision"] == current_rev
    assert "--expected-version 2" in stale_renew["next_action_command"]
    renewed = run_next_action(stale_renew["next_action_command"])
    assert renewed["ok"] is True and renewed["lease"]["version"] == 3

    # 3c. The CLI cannot upgrade a lease inspection to a second Todo mutation.
    stale_todo_cas = cli(
        "todo", "update", "--goal-id", "goal-a", "--todo-id", todo_id,
        "--agent-id", "agent-a", "--note", "With stale lease version",
        "--task-lease-idempotency-key", "exec-key-2", "--task-lease-expected-version", "2",
        ok=False,
    )
    assert stale_todo_cas["error_code"] == "version_mismatch"
    assert stale_todo_cas["lease_version"] == 3
    assert stale_todo_cas["lease_owner"] == "agent-a"
    lease_check = run_next_action(stale_todo_cas["next_action_command"])
    assert lease_check["ok"] is True and lease_check["lease"]["version"] == 3
    readback = read_canonical_todos_if_promoted(
        runtime_root=runtime, goal_id="goal-a", include_leases=True,
    )
    assert readback is not None
    assert stale_todo_cas["provider_revision"] == readback["provider_revision"]

    # A rejected transition cannot be replayed against a new grant to the same actor.
    missing_reason = cli(
        "todo", "update", "--goal-id", "goal-a", "--todo-id", todo_id,
        "--agent-id", "agent-a", "--status", "deferred",
        "--resume-when", "resume_at:2099-01-01T00:00:00Z",
        "--task-lease-idempotency-key", "exec-key-2", "--task-lease-expected-version", "3",
        ok=False,
    )
    assert missing_reason["error_code"] == "update_lease_status_transition_unsupported"
    assert missing_reason["lease_version"] == 3
    released = cli(
        "task-lease", "release", "--goal-id", "goal-a", "--todo-id", todo_id,
        "--owner", "agent-a", "--idempotency-key", "exec-key-2", "--expected-version", "3",
    )
    assert released["lease"]["status"] == "released"
    replacement = cli(
        "task-lease", "acquire", "--goal-id", "goal-a", "--todo-id", todo_id,
        "--owner", "agent-a", "--idempotency-key", "exec-key-3", "--expected-version", "3",
    )
    assert replacement["lease"]["version"] == 4
    before = cli("todo", "list", "--goal-id", "goal-a", "--todo-id", todo_id)
    checked = run_next_action(missing_reason["next_action_command"])
    assert checked["lease"]["version"] == 4
    current = cli("task-lease", "inspect", "--goal-id", "goal-a", "--todo-id", todo_id)
    assert current["lease"] == checked["lease"]
    assert current["lease"]["status"] == "active"
    after = cli("todo", "list", "--goal-id", "goal-a", "--todo-id", todo_id)
    assert after["todo"]["status"] == "open"
    assert after["authority_read"]["provider_revision"] == before["authority_read"]["provider_revision"]


@pytest.mark.skipif(
    sys.platform not in {"darwin", "linux"},
    reason="worktree lease fixture requires symlinks; Windows needs Developer Mode",
)
@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_cli_scoped_acquire_version_mismatch_preserves_write_scopes_worktree_and_ttl(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    project = (tmp_path / "project").resolve()
    worktree = (tmp_path / "worker a").resolve()
    runtime, registry = tmp_path / "runtime", tmp_path / "registry.json"

    def git(*args: object) -> None:
        subprocess.run(["git", *map(str, args)], capture_output=True, check=True)

    git("init", project)
    git(
        "-C", project, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.com",
        "commit", "--allow-empty", "-m", "fixture",
    )
    git("-C", project, "config", "remote.origin.url", "https://github.com/example/project.git")
    git("-C", project, "worktree", "add", "-b", "worker-a", worktree)
    (worktree / "src").mkdir(parents=True, exist_ok=True)
    (worktree / "docs").mkdir(parents=True, exist_ok=True)

    state = project / "state.md"
    state.write_text("# Synthetic scoped lease retry\n\n## Agent Todo\n", encoding="utf-8")
    registry.write_text(
        json.dumps(
            {
                "common_runtime_root": str(runtime),
                "goals": [
                    {
                        "id": "goal-scoped",
                        "repo": str(project),
                        "state_file": state.name,
                        "coordination": {"registered_agents": ["agent-a", "agent-b"]},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    from canonical_authority_fixture import initialize_canonical_authority
    from loopx.control_plane.coordination.authority_source_capture import build_todo_runtime_shadow_projection

    todo_id = "todo_scoped_retry"
    projection = build_todo_runtime_shadow_projection(
        goal_id="goal-scoped",
        handoff_mode="hard_lease",
        leases=[],
        todos=[
            {
                "schema_version": "todo_item_v0",
                "todo_id": todo_id,
                "role": "agent",
                "status": "open",
                "done": False,
                "text": "Scoped worktree lease retry",
                "archive_state": "active",
                "source_section": "Agent Todo",
                "index": 1,
                "task_class": "advancement_task",
                "claimed_by": "agent-a",
                "task_repository": "git:github.com/example/project",
                "required_write_scopes": ["src/**"],
            }
        ],
    )
    initialize_canonical_authority(runtime, "goal-scoped", projection, state_path=state, provider=provider)
    state.unlink()

    cli = partial(
        _run_cli, "--format", "json", "--registry", str(registry), "--runtime-root", str(runtime),
    )

    # 1. Acquire a scoped + worktree-bound lease, then release it at version 1.
    first = cli(
        "task-lease", "acquire", "--goal-id", "goal-scoped", "--todo-id", todo_id,
        "--owner", "agent-a", "--idempotency-key", "scoped-key-1",
        "--write-scope", "src/**", "--write-scope", "docs/**",
        "--write-worktree", str(worktree), "--ttl-seconds", "1200",
        "--expected-version", "0",
    )
    assert first["lease"]["version"] == 1
    assert first["lease"]["write_scopes"] == ["src/**", "docs/**"]
    initial_workspace = first["lease"]["write_workspace"]

    released = cli(
        "task-lease", "release", "--goal-id", "goal-scoped", "--todo-id", todo_id,
        "--owner", "agent-a", "--idempotency-key", "scoped-key-1",
        "--expected-version", "1",
    )
    assert released["lease"]["status"] == "released"
    assert released["lease"]["version"] == 1

    # 2. Re-acquire with stale --expected-version 0, explicit scopes, worktree, and TTL.
    stale_scoped = cli(
        "task-lease", "acquire", "--goal-id", "goal-scoped", "--todo-id", todo_id,
        "--owner", "agent-a", "--idempotency-key", "scoped-key-2",
        "--write-scope", "src/**", "--write-scope", "docs/**",
        "--write-worktree", str(worktree), "--ttl-seconds", "900",
        "--expected-version", "0",
        ok=False,
    )
    assert stale_scoped["ok"] is False
    assert stale_scoped["error_code"] == "version_mismatch"
    assert stale_scoped["lease_version"] == 1
    assert stale_scoped["current_status"] == "open"
    assert "scoped-key-1" not in json.dumps(stale_scoped)

    # Readback before retry confirms the lease record was not mutated.
    before_retry = cli("task-lease", "inspect", "--goal-id", "goal-scoped", "--todo-id", todo_id)
    assert before_retry["lease"]["status"] == "released"
    assert before_retry["lease"]["version"] == 1

    retry_tokens = shlex.split(stale_scoped["next_action_command"])
    assert "task-lease" in retry_tokens and "acquire" in retry_tokens
    scopes = [
        retry_tokens[idx + 1]
        for idx, tok in enumerate(retry_tokens)
        if tok == "--write-scope" and idx + 1 < len(retry_tokens)
    ]
    assert scopes == ["src/**", "docs/**"]
    assert retry_tokens[retry_tokens.index("--write-worktree") + 1] == str(worktree)
    assert retry_tokens[retry_tokens.index("--expected-version") + 1] == "1"
    assert retry_tokens[retry_tokens.index("--ttl-seconds") + 1] == "900"
    assert retry_tokens[retry_tokens.index("--idempotency-key") + 1] == "scoped-key-2"

    # Executing the emitted next_action_command acquires version 2 with identical scopes, worktree, and TTL.
    retried = run_next_action(stale_scoped["next_action_command"])
    assert retried["ok"] is True
    assert retried["lease"]["version"] == 2
    assert retried["lease"]["write_scopes"] == ["src/**", "docs/**"]
    assert retried["lease"]["acquire_ttl_seconds"] == 900
    assert retried["lease"]["write_workspace"] == initial_workspace

    # 3. Release version 2 and verify scoped acquire without --write-worktree preserves --write-scope too.
    released2 = cli(
        "task-lease", "release", "--goal-id", "goal-scoped", "--todo-id", todo_id,
        "--owner", "agent-a", "--idempotency-key", "scoped-key-2",
        "--expected-version", "2",
    )
    assert released2["lease"]["status"] == "released"

    stale_no_wt = cli(
        "task-lease", "acquire", "--goal-id", "goal-scoped", "--todo-id", todo_id,
        "--owner", "agent-a", "--idempotency-key", "scoped-key-3",
        "--write-scope", "src/**", "--expected-version", "0",
        ok=False,
    )
    assert stale_no_wt["error_code"] == "version_mismatch"
    assert stale_no_wt["lease_version"] == 2
    retry_no_wt_tokens = shlex.split(stale_no_wt["next_action_command"])
    assert "--write-worktree" not in retry_no_wt_tokens
    assert retry_no_wt_tokens[retry_no_wt_tokens.index("--write-scope") + 1] == "src/**"
    assert retry_no_wt_tokens[retry_no_wt_tokens.index("--expected-version") + 1] == "2"

    retried_no_wt = run_next_action(stale_no_wt["next_action_command"])
    assert retried_no_wt["ok"] is True
    assert retried_no_wt["lease"]["version"] == 3
    assert retried_no_wt["lease"]["write_scopes"] == ["src/**"]
    assert "write_workspace" not in retried_no_wt["lease"]
