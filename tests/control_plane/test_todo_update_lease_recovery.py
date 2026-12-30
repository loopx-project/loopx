"""Real provider CLI recovery: diagnostic rejection never grants or changes a lease."""
from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from canonical_authority_fixture import initialize_canonical_authority, promoted_create_fixture
from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
from loopx.control_plane.coordination.local_authority import read_canonical_todos_if_promoted
from loopx.control_plane.todos.markdown import render_todo_markdown
from loopx.control_plane.todos.completion_validation_store import read_completion_validation_declaration
from loopx.todos import add_goal_todo

pytestmark = pytest.mark.usefixtures("shared_module_sqlite_runtime")


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_validator_revision_uses_current_claim_through_public_cli(tmp_path, provider):
    registry, runtime, state = promoted_create_fixture(
        tmp_path, provider=provider, handoff_mode="hard_lease",
        registered_agents=["agent-a", "agent-b"],
    )
    created = add_goal_todo(
        registry_path=registry, goal_id="goal-a", role="agent", agent_id="agent-a",
        text="Validate the delivered behavior", claimed_by="agent-a",
        validation_command_json=json.dumps([sys.executable, "-c", "raise SystemExit(4)"]),
    )
    todo_id = created["todo_id"]
    state.unlink()  # The canonical provider must own revision and claim decisions.

    def cli(*args, ok=True):
        process = subprocess.run(
            [sys.executable, "-m", "loopx.cli", "--format", "json", "--registry", str(registry),
             "--runtime-root", str(runtime), *args, "--goal-id", "goal-a", "--todo-id", todo_id],
            capture_output=True, text=True, timeout=45,
        )
        assert (process.returncode == 0) is ok, process.stdout + process.stderr
        return json.loads(process.stdout)

    def snapshot():
        return read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="goal-a", include_leases=True)

    claim = cli("todo", "claim", "--agent-id", "agent-a", "--claimed-by", "agent-a",
                "--claim-operation-id", "validator-execution")
    proof = ("--claim-operation-id", claim["claim_operation_id"])
    before = snapshot()
    old_digest = before["todos"][0]["completion_validation_sha256"]
    marker = tmp_path / "validator-executed"
    argv = [sys.executable, "-c", f"from pathlib import Path; Path({str(marker)!r}).touch(); raise SystemExit(4)"]

    def revision(operation, provider_revision, *, actor="agent-a", extra=(), ok=True):
        return cli("todo", "update", "--agent-id", actor, "--update-operation-id", operation,
                   "--update-expected-provider-revision", provider_revision,
                   "--validation-command-json", json.dumps(argv), *extra, ok=ok)

    # Proof is required independently of the validator's provider CAS witness.
    missing = revision("missing-proof", before["provider_revision"], ok=False)
    assert missing["error_code"] == "lease_fence_required"
    assert snapshot() == before
    preview = revision("revise-validator", before["provider_revision"], extra=(*proof, "--dry-run"))
    assert preview["status"] == "planned"
    assert snapshot() == before
    assert not marker.exists()
    assert revision("revise-validator", before["provider_revision"], extra=proof)["status"] == "applied"
    updated = snapshot()
    todo = updated["todos"][0]
    assert todo["status"] == "open" and todo["completion_validation_required"] is True
    assert todo["completion_validation_sha256"] != old_digest
    history = todo["completion_validation_revision_history"]
    assert len(history) == 1
    assert history[0]["previous_declaration_sha256"] == old_digest
    assert history[0]["declaration_sha256"] == todo["completion_validation_sha256"]
    assert history[0]["actor_agent_id"] == "agent-a"
    stored = read_completion_validation_declaration(runtime_root=runtime, goal_id="goal-a", todo_id=todo_id)
    assert stored["validation_command_argv"] == argv
    assert updated["leases"] == before["leases"]
    assert revision("revise-validator", before["provider_revision"], extra=proof)["status"] == "replayed"
    assert snapshot() == updated
    assert not marker.exists(), "revision, preview and replay must not run the validator"

    for operation, provider_revision, actor, error in [
        ("stale-revision", before["provider_revision"], "agent-a", "provider_revision_mismatch"),
        ("foreign-claim", updated["provider_revision"], "agent-b", "claim_execution_unavailable"),
    ]:
        rejected = revision(operation, provider_revision, actor=actor, extra=proof, ok=False)
        assert rejected["error_code"] == error
        assert snapshot() == updated
        assert read_completion_validation_declaration(runtime_root=runtime, goal_id="goal-a", todo_id=todo_id) == stored

    failed = cli("todo", "complete", "--agent-id", "agent-a", *proof, "--evidence", "evidence:checked", ok=False)
    assert failed["validation_blocked_completion"] is True
    assert failed["validation_failure"]["validation_receipt"]["validation_declaration_sha256"] == todo["completion_validation_sha256"]
    assert marker.exists() and snapshot()["todos"][0]["status"] == "open"

    lease = cli("task-lease", "inspect")["lease"]
    cli("task-lease", "release", "--owner", "agent-a", "--idempotency-key", lease["idempotency_key"],
        "--expected-version", str(lease["version"]))
    retired = snapshot()
    assert revision("released-claim", retired["provider_revision"], extra=proof, ok=False)["error_code"] == "claim_execution_unavailable"
    assert snapshot() == retired
    cli("todo", "claim", "--agent-id", "agent-a", "--claimed-by", "agent-a", "--claim-operation-id", "next-execution")
    current = snapshot()
    assert revision("old-generation", current["provider_revision"], extra=proof, ok=False)["error_code"] == "claim_execution_unavailable"
    assert snapshot() == current
    # Existing explicit proof remains a legitimate transport for the same fence.
    lease = cli("task-lease", "inspect")["lease"]
    explicit = ("--task-lease-idempotency-key", lease["idempotency_key"], "--task-lease-expected-version", str(lease["version"]))
    argv = [sys.executable, "-c", "raise SystemExit(0)"]
    assert revision("explicit-proof", current["provider_revision"], extra=explicit)["status"] == "applied"
    completed = cli("todo", "complete", "--agent-id", "agent-a", "--claim-operation-id", "next-execution",
                    "--evidence", "evidence:validated")
    assert completed["validation_receipt"]["passed"] is True
    assert snapshot()["todos"][0]["status"] == "done"
    assert cli("task-lease", "inspect")["lease"]["status"] == "released"


@pytest.mark.parametrize(
    "provider,initial_state",
    [("file", "active"), ("sqlite", "released")],
    ids=["file-active", "sqlite-released"],
)
def test_execution_scoped_planning_recovery_through_public_cli(tmp_path: Path, provider: str, initial_state: str) -> None:
    mode = "hard_lease"
    runtime = tmp_path / "runtime"
    state = tmp_path / "ACTIVE_GOAL_STATE.md"
    state.write_text("# Synthetic display\n", encoding="utf-8")
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"schema_version": 1, "common_runtime_root": str(runtime), "goals": [{
        "id": "goal-recovery", "repo": str(tmp_path), "state_file": state.name,
        "coordination": {"registered_agents": ["agent-a", "agent-b"]},
    }]}), encoding="utf-8")
    projection = build_todo_runtime_shadow_projection(goal_id="goal-recovery", handoff_mode=mode, todos=[{
        "schema_version": "todo_item_v0", "source_section": "Agent Todo", "index": 1,
        "todo_id": "todo_recovery", "text": "Original task", "role": "agent", "status": "open",
        "done": False, "archive_state": "active", "claimed_by": "agent-a", "task_class": "advancement_task",
    }])
    initialize_canonical_authority(runtime, "goal-recovery", projection, state_path=state, provider=provider)
    state.unlink()
    registry_bytes = registry.read_bytes()

    def cli(*args: str, ok: bool = True) -> dict:
        completed = subprocess.run([sys.executable, "-m", "loopx.cli", "--format", "json",
            "--registry", str(registry), "--runtime-root", str(runtime), *args,
            "--goal-id", "goal-recovery", "--todo-id", "todo_recovery"],
            capture_output=True, text=True, timeout=45)
        payload = json.loads(completed.stdout)
        assert (completed.returncode == 0) is ok, (payload, completed.stderr)
        return payload

    def snapshot() -> dict:
        result = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="goal-recovery")
        assert result is not None
        return result

    first = cli("task-lease", "acquire", "--owner", "agent-a", "--idempotency-key", "first-execution", "--ttl-seconds", "60")
    if initial_state == "released":
        cli("task-lease", "release", "--owner", "agent-a", "--idempotency-key", "first-execution",
            "--expected-version", str(first["lease"]["version"]))
    before = snapshot()
    display_before = state.read_bytes() if state.exists() else None
    edit = ("todo", "update", "--agent-id", "agent-a", "--text", "Recovered edit", "--unblocks-todo-id", "todo_recovery")
    for dry in [("--dry-run",), ()]:
        rejected = cli(*edit, *dry, ok=False)
        assert rejected["error_code"] == ("lease_fence_required" if initial_state == "active" else "handoff_mode_requires_lease")
        assert rejected["handoff_mode"] == mode
        recovery = rejected["recovery"]
        assert recovery["action"] == "claim_task"
        assert recovery["lease_state"] == initial_state
        assert recovery["owner_relation"] == "same_owner"
        assert recovery["claim"]["command"] == "loopx todo claim"
        assert recovery["execution_authority_granted"] is False
        rendered = render_todo_markdown(rejected)
        assert f"handoff_mode: `{mode}`" in rendered
        assert "- claim: `loopx " in rendered
        assert "task-lease" not in json.dumps(recovery)
        assert "first-execution" not in rendered
        assert "first-execution" not in json.dumps(rejected)
        assert snapshot() == before
        assert (state.read_bytes() if state.exists() else None) == display_before
    acquired = cli(*recovery["claim"]["cli_args"], "--claim-operation-id", "new-execution")
    assert acquired["execution_managed"] and "lease" not in acquired
    proof = ("--claim-operation-id", acquired["claim_operation_id"])
    before = snapshot()
    stale = cli(*edit, "--task-lease-idempotency-key", "wrong-execution",
        "--task-lease-expected-version", str(first["lease"]["version"]), ok=False)
    assert stale["error_code"] == "lease_cas_mismatch"
    assert stale["recovery"]["action"] == "inspect_current_proof"
    assert snapshot() == before
    assert cli(*edit, *proof)["ok"] is True
    assert snapshot()["todos"][0]["text"] == "Recovered edit"
    completed = cli("todo", "complete", "--agent-id", "agent-a", *proof, "--evidence", "evidence:validated")
    assert completed["ok"]
    assert cli("task-lease", "inspect")["lease"]["status"] == "released"
    assert registry.read_bytes() == registry_bytes
    # Successful publication may materialize a derived display; it is not an input.
    assert "Recovered edit" in state.read_text(encoding="utf-8")


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_legacy_history_remains_readable_and_releasable_without_execution(tmp_path, provider):
    runtime, state, registry = tmp_path / "runtime", tmp_path / "state.md", tmp_path / "registry.json"
    state.write_text("# Retained legacy display\n")
    registry.write_text(json.dumps({"common_runtime_root": str(runtime), "goals": [{
        "id": "legacy-history", "repo": str(tmp_path), "state_file": state.name,
        "coordination": {"registered_agents": ["agent-a"]},
    }]}))
    now = datetime.now(UTC).replace(microsecond=0)
    lease = {"schema_version": "task_lease_v0", "goal_id": "legacy-history", "todo_id": "todo_history",
             "owner": "agent-a", "idempotency_key": "historical-execution", "version": 3, "lease_epoch": 2,
             "status": "active", "write_scopes": [], "acquire_ttl_seconds": 600,
             "acquired_at": now.isoformat(), "updated_at": now.isoformat(),
             "expires_at": (now + timedelta(minutes=10)).isoformat()}
    projection = build_todo_runtime_shadow_projection(goal_id="legacy-history", handoff_mode="legacy", todos=[{
        "schema_version": "todo_item_v0", "source_section": "Agent Todo", "index": 1,
        "todo_id": "todo_history", "text": "Retained task", "role": "agent", "status": "open",
        "done": False, "archive_state": "active", "claimed_by": "agent-a", "task_class": "advancement_task",
    }])
    projection["leases"] = [lease]
    initialize_canonical_authority(runtime, "legacy-history", projection, state_path=state, provider=provider)
    registry_bytes, display_bytes = registry.read_bytes(), state.read_bytes()

    def cli(*args, ok=True):
        child = subprocess.run([sys.executable, "-m", "loopx.cli", "--format", "json",
            "--registry", str(registry), "--runtime-root", str(runtime), *args,
            "--goal-id", "legacy-history", "--todo-id", "todo_history"],
            capture_output=True, text=True, timeout=45)
        assert (child.returncode == 0) is ok, child.stdout + child.stderr
        return json.loads(child.stdout)

    def snapshot():
        return read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="legacy-history", include_leases=True)

    before = snapshot()
    inspected = cli("task-lease", "inspect")
    assert inspected["active"] is False and inspected["lease"] == lease
    rejected = cli("task-lease", "acquire", "--owner", "agent-a", "--idempotency-key", "new-execution",
                   "--expected-version", "3", ok=False)
    assert rejected["error_code"] == "handoff_mode_retired"
    rejected = cli("todo", "update", "--agent-id", "agent-a", "--note", "Forbidden execution",
                   "--task-lease-idempotency-key", "historical-execution", "--task-lease-expected-version", "3", ok=False)
    assert rejected["error_code"] == "handoff_mode_retired"
    assert snapshot() == before
    release = ("task-lease", "release", "--owner", "agent-a", "--idempotency-key", "historical-execution",
               "--expected-version", "3")
    released = cli(*release)
    assert released["lease"]["status"] == "released"
    assert released["lease"]["version"] == 3 and released["lease"]["lease_epoch"] == 2
    after = snapshot()
    assert after["todos"] == before["todos"]
    assert cli(*release)["original_receipt"] == released["original_receipt"]
    assert snapshot() == after
    assert cli("task-lease", "inspect")["active"] is False
    assert registry.read_bytes() == registry_bytes and state.read_bytes() == display_bytes


@pytest.mark.parametrize(
    "provider,claimed,lease_state",
    [
        ("file", False, None),
        ("sqlite", True, None),
        ("file", True, "expired"),
        ("sqlite", True, "released"),
        ("sqlite", True, "active"),
    ],
    ids=["file-unclaimed-none", "sqlite-claimed-none", "file-claimed-expired", "sqlite-claimed-released", "sqlite-claimed-active"],
)
def test_blocked_edit_recovers_by_separate_lifecycle_before_execution(
    tmp_path: Path, provider: str, claimed: bool, lease_state: str | None,
) -> None:
    runtime = tmp_path / "runtime"
    state = tmp_path / "ACTIVE_GOAL_STATE.md"
    state.write_text("# Synthetic display\n", encoding="utf-8")
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"schema_version": 1, "common_runtime_root": str(runtime), "goals": [{
        "id": "goal-recovery", "repo": str(tmp_path), "state_file": state.name,
        "coordination": {"registered_agents": ["agent-a", "agent-b"]},
    }]}), encoding="utf-8")
    todo = {
        "schema_version": "todo_item_v0", "source_section": "Agent Todo", "index": 1,
        "todo_id": "todo_recovery", "text": "Original acceptance", "role": "agent", "status": "blocked",
        "done": False, "archive_state": "active", "priority": "P2", "task_class": "advancement_task",
        "completion_validation_required": True,
        **({"claimed_by": "agent-a"} if claimed else {}),
    }
    projection = build_todo_runtime_shadow_projection(
        goal_id="goal-recovery", handoff_mode="hard_lease", todos=[todo],
    )
    if lease_state is not None:
        projection["leases"] = [{
            "schema_version": "task_lease_v0", "goal_id": "goal-recovery", "todo_id": "todo_recovery",
            "owner": "agent-a", "idempotency_key": "old-execution", "status": "released" if lease_state == "released" else "active",
            "version": 5, "lease_epoch": 3, "expires_at": "2099-01-01T00:00:00Z" if lease_state == "active" else "2020-01-01T00:00:00Z",
            "write_scopes": [],
        }]
    initialize_canonical_authority(runtime, "goal-recovery", projection, state_path=state, provider=provider)
    state.unlink()

    def cli(*args: str, ok: bool = True) -> dict:
        completed = subprocess.run([sys.executable, "-m", "loopx.cli", "--format", "json",
            "--registry", str(registry), "--runtime-root", str(runtime), *args,
            "--goal-id", "goal-recovery", "--todo-id", "todo_recovery"],
            capture_output=True, text=True, timeout=45)
        payload = json.loads(completed.stdout)
        assert (completed.returncode == 0) is ok, (payload, completed.stderr)
        return payload

    def snapshot() -> dict:
        result = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="goal-recovery")
        assert result is not None
        return result

    before = snapshot()
    for dry in [("--dry-run",), ()]:
        rejected = cli("todo", "update", "--agent-id", "agent-a", "--status", "open", "--note", "Reviewed note", *dry, ok=False)
        # An active execution retained on an already blocked Todo is divergent;
        # it must not be reclassified as ordinary missing-proof recovery.
        expected_error = "handoff_mode_lease_claim_divergence" if lease_state == "active" else "handoff_mode_requires_lease"
        assert rejected["error_code"] == expected_error
        recovery = rejected["recovery"]
        assert recovery["action"] == "resolve_lifecycle_edit"
        assert recovery["execution_authority_granted"] is False
        if lease_state == "active":
            assert "retry" not in recovery
        else:
            assert "--status open" in recovery["retry"]["command"]
            assert "--reason" in render_todo_markdown(rejected)
        assert "acquire" not in recovery
        assert snapshot() == before
    if claimed:
        foreign = cli("todo", "update", "--agent-id", "agent-b", "--status", "open", "--note", "Foreign edit", ok=False)
        assert foreign["error_code"] == "update_owner_mismatch"
        assert foreign["recovery"]["execution_authority_granted"] is False
        assert "retry" not in foreign["recovery"] and "acquire" not in foreign["recovery"]
        assert foreign["recovery"]["claimed_by"] == "agent-a"
        assert snapshot() == before
    unknown = cli("todo", "update", "--agent-id", "agent-unknown", "--status", "open", "--note", "Foreign edit", ok=False)
    assert unknown["error_code"] == "actor_not_registered"
    assert snapshot() == before
    stale = cli("todo", "update", "--agent-id", "agent-a", "--status", "open", "--note", "Reviewed note",
        "--task-lease-idempotency-key", "obsolete-execution", "--task-lease-expected-version", "1", ok=False)
    assert "--clear-resume-when" not in stale.get("recovery", {}).get("retry", {}).get("command", "")
    assert snapshot() == before
    if lease_state == "active":
        live = cli("todo", "update", "--agent-id", "agent-a", "--status", "open", "--clear-resume-when",
            "--reason", "Reviewed prerequisites", ok=False)
        assert live["error_code"] == "blocked_lifecycle_active_lease"
        assert snapshot() == before
        return

    reopen = ("todo", "update", "--agent-id", "agent-a", "--status", "open", "--clear-resume-when",
        "--reason", "Reviewed prerequisites; original acceptance remains", "--update-operation-id", "reopen-once")
    assert cli(*reopen, "--dry-run")["status"] == "planned"
    assert snapshot() == before
    applied = cli(*reopen)
    assert applied["blocked_lifecycle_transition"]["execution_authority_granted"] is False
    opened = snapshot()
    assert opened["todos"][0]["status"] == "open"
    for field in ("text", "priority", "task_class", "completion_validation_required"):
        assert opened["todos"][0][field] == before["todos"][0][field]
    assert opened["todos"][0].get("claimed_by") == before["todos"][0].get("claimed_by")
    assert cli(*reopen)["status"] == "replayed"
    assert snapshot() == opened
    if claimed:
        execution = cli("task-lease", "acquire", "--owner", "agent-a", "--idempotency-key", "fresh-execution",
            "--expected-version", "0" if lease_state is None else "5")
    else:
        execution = cli("todo", "claim", "--agent-id", "agent-a", "--claimed-by", "agent-a",
            "--task-lease-idempotency-key", "fresh-execution")
    version = str(execution["lease"]["version"])
    assert cli("todo", "update", "--agent-id", "agent-a", "--note", "Reviewed note",
        "--task-lease-idempotency-key", "fresh-execution", "--task-lease-expected-version", version)["ok"]
    assert snapshot()["todos"][0]["note"] == "Reviewed note"
    cli("task-lease", "release", "--owner", "agent-a", "--idempotency-key", "fresh-execution", "--expected-version", version)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize(
    ("registered_agents", "expected_reason_code"),
    [
        ([], None),
        (["agent-a"], "actor_required"),
    ],
)
def test_actorless_hard_lease_cli_recovery_across_update_complete_and_supersede(
    tmp_path: Path,
    provider: str,
    registered_agents: list[str],
    expected_reason_code: str | None,
) -> None:
    registry, runtime, state = promoted_create_fixture(
        tmp_path,
        provider=provider,
        handoff_mode="hard_lease",
        registered_agents=registered_agents,
    )
    created = add_goal_todo(
        registry_path=registry,
        goal_id="goal-a",
        role="agent",
        text="Track merged upstream PRs",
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
                "--goal-id",
                "goal-a",
                "--todo-id",
                todo_id,
            ],
            capture_output=True,
            text=True,
            timeout=45,
        )
        payload = json.loads(completed.stdout)
        assert (completed.returncode == 0) is ok, (payload, completed.stderr)
        return payload

    def snapshot() -> dict:
        result = read_canonical_todos_if_promoted(
            runtime_root=runtime, goal_id="goal-a", include_leases=True
        )
        assert result is not None
        return result

    before = snapshot()
    for command_args in (
        ("todo", "update", "--note", "Updated note"),
        ("todo", "complete"),
        ("todo", "supersede", "--reason", "Merged upstream"),
    ):
        if not registered_agents:
            preview = cli(*command_args, "--dry-run")
            assert preview["ok"] is True
            assert "recovery" not in preview
            assert snapshot() == before
            continue
        for dry_args in (("--dry-run",), ()):
            rejected = cli(*command_args, *dry_args, ok=False)
            assert rejected["error_code"] == "handoff_mode_requires_lease"
            assert rejected["handoff_mode"] == "hard_lease"
            recovery = rejected["recovery"]
            assert recovery["action"] == "resolve_acquire_rejection"
            assert recovery["reason_code"] == expected_reason_code
            assert recovery["execution_authority_granted"] is False
            assert "--agent-id" in recovery["reason"]
            assert snapshot() == before

    # Explicit stale proof must not trigger actorless missing-proof recovery on terminal commands.
    stale_complete = cli(
        "todo",
        "complete",
        "--task-lease-idempotency-key",
        "stale-proof",
        "--task-lease-expected-version",
        "1",
        ok=False,
    )
    assert stale_complete["error_code"] == "handoff_mode_requires_lease"
    assert "recovery" not in stale_complete
    assert snapshot() == before

    if registered_agents:
        claim = cli("todo", "claim", "--agent-id", "agent-a", "--claimed-by", "agent-a")
        claimed = snapshot()
        for args in (("complete",), ("supersede", "--reason", "Replaced")):
            refused = cli("todo", *args, ok=False)
            assert refused["error_code"] == "actor_required"
            assert refused["changed"] is False
            assert refused["recovery"]["execution_authority_granted"] is False
            assert "--agent-id" in refused["recovery"]["reason"]
            assert snapshot() == claimed
        completed = cli("todo", "complete", "--agent-id", "agent-a",
                        "--claim-operation-id", claim["claim_operation_id"])
        assert completed["ok"] is True
        assert snapshot()["todos"][0]["status"] == "done"

    # The quiescent policy switch must preserve unscoped completion.
    if not registered_agents:
        switched = subprocess.run(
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
                "handoff-mode",
                "set",
                "--goal-id",
                "goal-a",
                "--mode",
                "soft_claim",
            ],
            capture_output=True,
            text=True,
            timeout=45,
        )
        assert switched.returncode == 0, switched.stdout + switched.stderr
        completed = cli("todo", "complete")
        assert completed["ok"] is True
        assert snapshot()["todos"][0]["status"] == "done"
