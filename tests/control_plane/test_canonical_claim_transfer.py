"""Public handover -> recipient edit/completion, including projection recovery."""
import contextlib
import io
import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from canonical_authority_fixture import (
    initialize_canonical_authority,
    managed_module_sqlite_runtime,
)

from loopx.cli import main as cli_main
from loopx.control_plane.coordination.local_authority import CanonicalAuthorityRequired
from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
from loopx.control_plane.work_items.task_lease import transfer_task_lease

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True, scope="module")
def _module_sqlite_runtime(tmp_path_factory):
    with managed_module_sqlite_runtime(tmp_path_factory, prefix="canonical-claim-transfer-"):
        yield


def _invoke_in_process(cli_args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    old_cwd = os.getcwd()
    try:
        os.chdir(cwd)
        with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
            try:
                code = cli_main(cli_args)
                returncode = 0 if code is None else int(code)
            except SystemExit as exc:
                if exc.code is None:
                    returncode = 0
                elif isinstance(exc.code, int):
                    returncode = exc.code
                else:
                    stderr_buf.write(str(exc.code) + "\n")
                    returncode = 1
    finally:
        os.chdir(old_cwd)
    return subprocess.CompletedProcess(
        args=["loopx", *cli_args],
        returncode=returncode,
        stdout=stdout_buf.getvalue(),
        stderr=stderr_buf.getvalue(),
    )


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("reviewed", [False, True])
def test_public_claim_transfer_recipient_and_projection_recovery(tmp_path, provider, reviewed):
    runtime, state, registry = tmp_path / "runtime", tmp_path / "state.md", tmp_path / "registry.json"
    goal, target = "claim-transfer", "todo_transfer"
    state.write_text("# Synthetic handover\n\nNarrative survives projection.\n\n## Agent Todo\n")
    registry.write_text(json.dumps({"common_runtime_root": str(runtime), "goals": [{
        "id": goal, "repo": str(tmp_path), "state_file": state.name,
        "coordination": {"registered_agents": ["agent-a", "agent-b"]},
    }]}))
    projection = build_todo_runtime_shadow_projection(goal_id=goal, handoff_mode="hard_lease", leases=[], todos=[{
        "schema_version": "todo_item_v0", "todo_id": target, "role": "agent", "status": "open", "done": False,
        "text": "Hand over and finish the same canonical work", "archive_state": "active", "source_section": "Agent Todo",
        "index": 1, "task_class": "advancement_task", "claimed_by": "agent-a",
    }])
    initialize_canonical_authority(runtime, goal, projection, state_path=state, provider=provider)
    cli_repo = Path(os.environ.get("LOOPX_LEASE_REPLAY_REPO", REPO))

    def cli(command, *args, expected_exit=0, via_subprocess: bool = False):
        cli_args = [
            "--registry",
            str(registry),
            "--format",
            "json",
            *command,
            "--goal-id",
            goal,
            "--todo-id",
            target,
            *args,
        ]
        if via_subprocess:
            child = subprocess.run(
                [sys.executable, "-m", "loopx.cli", *cli_args],
                cwd=cli_repo,
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
        else:
            child = _invoke_in_process(cli_args, cli_repo)
        assert child.returncode == expected_exit, child.stdout + child.stderr
        return json.loads(child.stdout)

    transfer = ["--owner", "agent-a", "--idempotency-key", "source-a", "--expected-version", "1",
                "--new-owner", "agent-b", "--new-idempotency-key", "receiver-b", "--ttl-seconds", "600"]
    acquired = cli(["task-lease", "acquire"], "--owner", "agent-a", "--idempotency-key", "source-a",
                   "--expected-version", "0", "--ttl-seconds", "600", "--write-scope", "src/**")
    assert acquired["lease"]["version"] == 1
    # The old lease-only command keeps its exact authority boundary.
    old = cli(["task-lease", "transfer"], *transfer, expected_exit=1)
    assert old["error_code"] == "owner_conflicts_with_claim"
    handover = [*transfer, "--transfer-claim"]
    if reviewed:
        def inspect_revision():
            return cli(["handoff", "inspect"], "--agent-id", "agent-a", "--session-id", "send",
                       "--workspace", str(tmp_path))["provider_revision"]

        before = inspect_revision()
        repair = cli(["task-lease", "transfer"], *transfer, "--expected-revision", before, expected_exit=1)
        assert repair["recovery"]["requires_flags"] == ["--transfer-claim"]
        assert before in " ".join(repair["recovery"]["cli_args"])
        assert cli(["task-lease", "inspect"], "--expected-revision", before, expected_exit=1)["recovery"][
            "remove_flags"] == ["--expected-revision"]
        for blank in ("", "   "):
            assert not cli(["task-lease", "transfer"], *handover, "--expected-revision", blank, expected_exit=1)["ok"]
        assert cli(["todo", "update"], "--agent-id", "agent-a", "--note", "New evidence",
                   "--task-lease-idempotency-key", "source-a", "--task-lease-expected-version", "1")["ok"]
        current_revision = inspect_revision()
        assert current_revision != before
        stale = cli(["task-lease", "transfer"], *handover, "--expected-revision", before, expected_exit=1)
        assert stale["error_code"] == "provider_revision_mismatch"
        assert stale["source_authority"] == provider + "_v0" and not stale["legacy_fallback_used"]
        assert "handoff_mode" not in stale
        assert inspect_revision() == current_revision
        assert cli(["task-lease", "inspect"])["lease"] == acquired["lease"]
        assert cli(["todo", "list"])["todo"]["claimed_by"] == "agent-a"
        handover.extend(["--expected-revision", current_revision])
    # Make only the display unavailable, after canonical authority exists.
    original_text = state.read_text()
    state.unlink()
    state.mkdir()
    result = cli(["task-lease", "transfer"], *handover)
    assert result["ok"] and result["transferred"] and result["transfer_claim"]
    assert result["claimed_by"] == "agent-b" and result["todo_changed"]
    assert result["lease"]["version"] == result["lease"]["lease_epoch"] == 2
    assert result["source_authority"] == provider + "_v0"
    assert result["projection_delivery"] == "pending"
    assert result["projection_outbox"]["retry_business_mutation"] is False
    assert cli(["todo", "list"])["todo"]["claimed_by"] == "agent-b"
    state.rmdir()
    state.write_text(original_text)
    replay = cli(["task-lease", "transfer"], *handover)
    assert replay["status"] == "replayed"
    if reviewed:
        assert cli(["todo", "list"])["todo"]["note"] == "New evidence"
        for pin in ([], ["--expected-revision", before]):
            mismatch = cli(["task-lease", "transfer"], *transfer, "--transfer-claim", *pin, expected_exit=1)
            assert mismatch["error_code"] == "coordination_operation_identity_mismatch"
            assert "handoff_mode" not in mismatch
    assert replay["original_receipt"] == result["original_receipt"]
    assert replay["provider_revision"] == result["provider_revision"]
    assert replay["projection_delivery"] in {"delivered", "current"}
    assert "Narrative survives projection." in state.read_text()
    assert "claimed_by=agent-b" in state.read_text()
    stale = cli(["todo", "update"], "--agent-id", "agent-a", "--note", "Old executor",
                "--task-lease-idempotency-key", "source-a", "--task-lease-expected-version", "1", expected_exit=1)
    assert not stale["ok"]
    updated = cli(["todo", "update"], "--agent-id", "agent-b", "--note", "Recipient continued the work",
                  "--task-lease-idempotency-key", "receiver-b", "--task-lease-expected-version", "2")
    assert updated["ok"]
    readback = cli(["task-lease", "inspect"])
    assert readback["active"] and readback["lease"]["owner"] == "agent-b"
    assert readback["lease"]["write_scopes"] == ["src/**"]
    complete = cli(["todo", "complete"], "--agent-id", "agent-b", "--task-lease-idempotency-key", "receiver-b",
                   "--task-lease-expected-version", "2", "--evidence", "validation://claim-transfer", "--no-follow-up")
    assert complete["ok"]
    current = cli(["todo", "list"])
    assert current["todo"]["status"] == "done"
    current_lease = cli(["task-lease", "inspect"], via_subprocess=True)
    assert current_lease["lease"]["status"] == "released" and not current_lease["active"]
    historical = cli(["task-lease", "transfer"], *handover)
    assert historical["original_receipt"] == result["original_receipt"]
    assert historical["lease"]["status"] == "active"
    assert cli(["todo", "list"])["todo"]["status"] == "done"
    assert cli(["task-lease", "inspect"])["lease"] == current_lease["lease"]
    assert not (runtime / "goals" / goal / "task-leases" / f"{target}.json").exists()


@pytest.mark.parametrize(
    ("handoff_mode", "output_format"),
    [
        ("legacy", "json"),
        ("soft_claim", "markdown"),
        ("hard_lease", None),
        ("hard_lease", "json"),
    ],
)
def test_claim_transfer_never_emulates_a_legacy_two_write_handover(tmp_path, handoff_mode, output_format):
    registry = tmp_path / "registry.json"
    runtime = tmp_path / "runtime"
    state = tmp_path / "state.md"
    state.write_text(f"---\nhandoff_mode: {handoff_mode}\n---\n"
                     "# Retained source\n\n## Agent Todo\n- [ ] Historical work <!-- todo_id=todo_example -->\n")
    lease_path = runtime / "goals/example/task-leases/todo_example.json"
    lease_path.parent.mkdir(parents=True)
    now = datetime.now(UTC).replace(microsecond=0)
    lease_path.write_text(json.dumps({
        "schema_version": "task_lease_v0", "goal_id": "example", "todo_id": "todo_example",
        "owner": "agent-a", "idempotency_key": "source-a", "version": 1, "lease_epoch": 1,
        "status": "active", "write_scopes": ["src/**"],
        "acquire_ttl_seconds": 600, "acquired_at": now.isoformat(), "updated_at": now.isoformat(),
        "expires_at": (now + timedelta(minutes=10)).isoformat(),
    }))
    original_state, original_lease = state.read_bytes(), lease_path.read_bytes()
    registry.write_text(json.dumps({
        "common_runtime_root": str(runtime),
        "goals": [{
            "id": "example",
            "repo": str(tmp_path),
            "state_file": "state.md",
            "coordination": {
                "registered_agents": ["agent-a", "agent-b"],
                "agent_model": "peer_v1",
            },
        }],
    }))
    with pytest.raises(CanonicalAuthorityRequired, match="Canonical authority is required") as caught:
        transfer_task_lease(registry_path=registry, runtime_root=runtime, goal_id="example",
            todo_id="todo_example", owner="agent-a", idempotency_key="source-a", expected_version=1,
            new_owner="agent-b", new_idempotency_key="receiver-b", transfer_claim=True)
    assert caught.value.code == "canonical_authority_required"
    assert caught.value.payload["operation"] == "task_lease_transfer"
    assert caught.value.payload["write_admitted"] is False
    child = subprocess.run([
        sys.executable, "-m", "loopx.cli", "--registry", str(registry),
        *(["--format", output_format] if output_format is not None else []),
        "task-lease", "transfer", "--goal-id", "example", "--todo-id", "todo_example",
        "--owner", "agent-a", "--idempotency-key", "source-a", "--expected-version", "1",
        "--new-owner", "agent-b", "--new-idempotency-key", "receiver-b", "--transfer-claim",
    ], cwd=REPO, capture_output=True, text=True, timeout=60, check=False)
    assert child.returncode == 1, child.stdout + child.stderr
    assert "Traceback" not in child.stderr
    if output_format == "json":
        rejected = json.loads(child.stdout)
        assert rejected["error_code"] == "canonical_authority_required"
        assert rejected["write_admitted"] is False
        assert rejected["recovery"] == {"action": "migrate_goal_authority", "backup_required": True}
    else:
        assert "canonical_authority_required" in child.stdout
        assert "migrate_goal_authority" in child.stdout
        assert "backup_required: `True`" in child.stdout
    assert state.read_bytes() == original_state
    assert lease_path.read_bytes() == original_lease
