"""Ordinary task intent uses the real canonical CLI and Chat action owner."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import subprocess
import sys

import pytest

from canonical_authority_fixture import isolate_sqlite_runtime, promoted_create_fixture
from loopx.cli import main as cli_main
from loopx.control_plane.collaboration.action_store import ChatActionStore
from loopx.chat.actions import ChatActionService
from loopx.control_plane import effect_runtime
from loopx.control_plane.coordination.local_authority import read_canonical_todos_if_promoted
from loopx.control_plane.todos.mutation_api import add_goal_todo


@pytest.fixture(params=["file", "sqlite"])
def journey(tmp_path, monkeypatch, request):
    if request.param == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    registry, runtime, state = promoted_create_fixture(
        tmp_path, provider=request.param, handoff_mode="hard_lease", registered_agents=["agent-a", "agent-b"])
    task = add_goal_todo(registry_path=registry, goal_id="goal-a", role="agent",
        text="Validate the original task", claimed_by="agent-a", agent_id="agent-a",
        task_class="advancement_task", action_kind="implement")
    todo_id = task["todo_id"]

    def cli(*args, ok=True):
        argv = [
            "--format", "json", "--registry", str(registry), "--runtime-root", str(runtime),
            *(str(arg) for arg in args), "--goal-id", "goal-a", "--todo-id", todo_id,
        ]
        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()
        with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
            try:
                code = cli_main(argv)
            except SystemExit as exc:
                if exc.code is None:
                    code = 0
                elif isinstance(exc.code, int):
                    code = exc.code
                else:
                    stderr_buf.write(str(exc.code))
                    code = 1
        payload = json.loads(stdout_buf.getvalue())
        assert (code == 0) is ok, (payload, stderr_buf.getvalue())
        return payload

    try:
        yield cli, todo_id, registry, runtime
    finally:
        if request.param == "sqlite":
            scoped_dir = effect_runtime._runtime_dir()
            if any(scoped_dir.glob("runtime-*.json")):
                effect_runtime.restart_effect_runtime(wait_for_exit=True)
            effect_runtime.close_stale_cleanup_sweeps(runtime_dir=scoped_dir)


def test_cli_copy_pause_resume_defer_without_lease_bookkeeping(journey):
    cli, _, registry, runtime = journey
    lease = cli("task-lease", "acquire", "--owner", "agent-a", "--idempotency-key", "original")["lease"]
    original = cli("todo", "list")["todo"]
    assert cli("todo", "update", "--agent-id", "agent-a", "--note", "Administrative note")["ok"]
    assert cli("task-lease", "inspect")["lease"] == lease
    pause = ("todo", "update", "--agent-id", "agent-a", "--status", "blocked", "--reason", "Owner paused",
        "--note", "Keep the original acceptance", "--evidence", "evidence:owner-pause", "--update-operation-id", "pause-once")
    assert cli(*pause, "--dry-run")["status"] == "planned"
    assert cli("task-lease", "inspect")["lease"] == lease
    applied = cli(*pause)
    assert applied["blocked_lifecycle_transition"]["lease_retirement"] == "released"
    assert cli(*pause)["status"] == "replayed"
    paused = cli("todo", "list")["todo"]
    assert paused["status"] == "blocked" and paused["done"] is False
    assert paused["note"] == "Keep the original acceptance"
    assert paused["evidence"] == "evidence:owner-pause"
    assert paused["text"] == original["text"] and paused["claimed_by"] == "agent-a"
    stale = cli("todo", "update", "--agent-id", "agent-a", "--note", "Stale execution",
        "--task-lease-idempotency-key", "original", "--task-lease-expected-version", str(lease["version"]), ok=False)
    assert stale["ok"] is False
    inspect = stale["recovery"]["inspect"]["cli_args"]
    assert f"--registry={registry}" in inspect and f"--runtime-root={runtime}" in inspect
    inspected = subprocess.run([sys.executable, "-m", "loopx.cli", *inspect], capture_output=True, text=True, timeout=60)
    assert inspected.returncode == 0, inspected.stderr
    assert json.loads(inspected.stdout)["lease"]["status"] == "released"
    resumed = cli("todo", "update", "--agent-id", "agent-a", "--status", "open", "--reason", "Owner resumed", "--note", "Resume context")
    assert resumed["blocked_lifecycle_transition"]["execution_authority_granted"] is False
    assert cli("task-lease", "inspect")["lease"]["status"] == "released"
    deferred = cli("todo", "update", "--agent-id", "agent-a", "--status", "deferred", "--reason", "Wait for owner",
        "--resume-when", "resume_at:2099-01-01T00:00:00Z", "--note", "Deferral context", "--evidence", "evidence:wait")
    assert deferred["deferred_transition"]["execution_authority_granted"] is False
    assert cli("todo", "list")["todo"]["status"] == "deferred"
    resumed = cli("todo", "update", "--agent-id", "agent-a", "--status", "open", "--note", "Explicit resume", "--reason", "Owner resumed")
    assert resumed["deferred_resume_transition"]["execution_authority_granted"] is False
    readback = cli("todo", "list")["todo"]
    assert readback["status"] == "open" and readback.get("resume_when") is None
    refused = cli("todo", "update", "--agent-id", "agent-a", "--status", "blocked", "--reason", "Pause",
        "--text", "Replace the acceptance while pausing", ok=False)
    assert refused["recovery"]["action"] == "resolve_lifecycle_edit"
    assert "--text" in refused["recovery"]["retry"]["remove_flags"]
    assert cli("todo", "list")["todo"] == readback


@pytest.mark.parametrize("retained", ["absent", "released"])
def test_deferred_wait_edit_recovers_by_reviewed_resume_then_deferral(journey, retained):
    cli, _, _, runtime = journey
    text = "Original requirements\n" + "完整验收 🙂 " * 80 + "FINAL_ACCEPTANCE"
    cli("todo", "update", "--agent-id", "agent-a", "--text", text,
        "--note", "Preserve this context", "--evidence", "evidence:original", "--priority", "P2")
    if retained == "released":
        cli("task-lease", "acquire", "--owner", "agent-a", "--idempotency-key", "original")
    cli("todo", "update", "--agent-id", "agent-a", "--status", "deferred",
        "--reason", "Wait for the original event", "--resume-when", "resume_at:2099-01-01T00:00:00Z")

    def snapshot():
        return read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="goal-a", include_leases=True)

    before = snapshot()
    original = before["todos"][0]
    wait_edit = ("todo", "update", "--agent-id", "agent-a", "--status", "deferred",
        "--reason", "Reviewed the next observation", "--resume-when", "resume_at:2099-02-01T00:00:00Z")
    # A diagnostic is not permission to rewrite a suspended task or consume its
    # released execution. Its proposed recovery must reach a lawful state.
    rejected = cli(*wait_edit, ok=False)
    assert snapshot() == before
    recovery = rejected["recovery"]
    assert recovery["execution_authority_granted"] is False
    retry = recovery["retry"]
    args = retry["cli_args"]
    assert args[args.index("--status") + 1] == "open"
    assert "--clear-resume-when" in args and "--resume-when" in retry["remove_flags"]
    assert {"--reason", "--update-operation-id", "--update-expected-provider-revision"} <= set(retry["requires_flags"])
    assert "acquire" not in recovery

    wrong_owner = cli("todo", "update", "--agent-id", "agent-b", "--status", "open",
        "--clear-resume-when", "--reason", "Cannot review another owner's wait", ok=False)
    assert wrong_owner["error_code"] == "update_owner_mismatch"
    assert "retry" not in wrong_owner["recovery"]
    if retained == "released":
        old = before["leases"][0]
        refused = cli(*wait_edit, "--task-lease-idempotency-key", old["idempotency_key"],
            "--task-lease-expected-version", str(old["version"]), ok=False)
        assert refused["recovery"]["action"] == "inspect_current_proof"
        assert "retry" not in refused["recovery"]
    assert snapshot() == before

    def retry_cli(*extra):
        child = subprocess.run([sys.executable, "-m", "loopx.cli", "--format", "json", *args, *extra],
            capture_output=True, text=True, timeout=60)
        assert child.returncode == 0, child.stdout + child.stderr
        return json.loads(child.stdout)

    reviewed = ("--reason", "Owner reviewed the old wait before revising it",
        "--update-operation-id", "resume-for-wait-edit",
        "--update-expected-provider-revision", before["provider_revision"])
    assert retry_cli(*reviewed, "--dry-run")["status"] == "planned"
    assert snapshot() == before
    resumed = retry_cli(*reviewed)
    assert resumed["deferred_resume_transition"]["execution_authority_granted"] is False
    opened = snapshot()
    assert opened["todos"][0]["status"] == "open"
    assert opened["todos"][0].get("resume_when") is None
    assert opened["leases"] == before["leases"]
    assert retry_cli(*reviewed)["status"] == "replayed"
    assert snapshot() == opened

    # Each new intent uses the current CAS; a historical recovery receipt cannot
    # authorize the subsequent wait or revive the retired execution.
    stale = cli(*wait_edit, "--update-operation-id", "stale-wait-edit",
        "--update-expected-provider-revision", before["provider_revision"], ok=False)
    assert stale["error_code"] == "provider_revision_mismatch"
    assert snapshot() == opened
    rearm = (*wait_edit, "--update-operation-id", "reviewed-wait-edit",
        "--update-expected-provider-revision", opened["provider_revision"])
    applied = cli(*rearm)
    assert applied["deferred_transition"]["execution_authority_granted"] is False
    after = snapshot()
    task = after["todos"][0]
    assert task["status"] == "deferred" and task["resume_when"] == "resume_at:2099-02-01T00:00:00Z"
    changed = {"status", "reason", "resume_when", "updated_at", "last_actor_agent_id"}
    assert {k: v for k, v in original.items() if k not in changed} == {
        k: v for k, v in task.items() if k not in changed}
    assert after["leases"] == before["leases"]
    assert cli(*rearm)["status"] == "replayed"
    assert snapshot() == after
    assert retry_cli(*reviewed)["status"] == "replayed"
    assert snapshot() == after, "historical resume cannot replace the newer reviewed wait"


def test_chat_uses_same_atomic_owner_and_refuses_changed_review_basis(journey, tmp_path):
    cli, todo_id, registry, runtime = journey
    cli("todo", "update", "--agent-id", "agent-a", "--task-repository", "git:github.com/example/original")
    cli("task-lease", "acquire", "--owner", "agent-a", "--idempotency-key", "chat-execution")
    cli("todo", "update", "--agent-id", "agent-a", "--task-repository", "git:github.com/example/revised")
    cli("todo", "update", "--agent-id", "agent-a", "--note", "Original task context")
    service = ChatActionService(store=ChatActionStore(tmp_path / "actions"), registry_path=registry,
        runtime_root_override=str(runtime))

    def preview(key, **parameters):
        return service.preview({"action_kind": "todo.update", "summary": "Owner task operation", "idempotency_key": key,
            "context": {"kind": "todo", "goal_id": "goal-a", "todo_id": todo_id},
            "normalized_parameters": {"goal_id": "goal-a", "todo_id": todo_id, "agent_id": "agent-a", **parameters}})

    before = cli("task-lease", "inspect")["lease"]
    paused = preview("chat-pause", operation="block", note="Pause with context")
    assert cli("task-lease", "inspect")["lease"] == before
    result = service.apply(paused["proposal_id"])
    assert result["proposal"]["status"] == "applied"
    assert cli("task-lease", "inspect")["lease"]["status"] == "released"
    paused_todo = cli("todo", "list")["todo"]
    assert paused_todo["note"] == "Original task context" and paused_todo["reason"] == "Pause with context"
    resume = preview("chat-resume", operation="edit", status="open")
    assert service.apply(resume["proposal_id"])["proposal"]["status"] == "applied"
    resumed_todo = cli("todo", "list")["todo"]
    assert resumed_todo["status"] == "open" and resumed_todo["note"] == "Original task context"
    priority = preview("chat-priority", operation="edit", priority="P2")
    cli("todo", "update", "--agent-id", "agent-a", "--note", "Intervening task change")
    assert service.apply(priority["proposal_id"])["proposal"]["status"] == "stale"
    assert cli("todo", "list")["todo"].get("priority") != "P2"


def test_source_bound_chat_text_edit_preserves_its_original_lease(journey, tmp_path):
    cli, todo_id, registry, runtime = journey
    lease = cli("task-lease", "acquire", "--owner", "agent-a", "--idempotency-key", "original-editor-lease")["lease"]
    service = ChatActionService(store=ChatActionStore(tmp_path / "actions"), registry_path=registry,
        runtime_root_override=str(runtime))
    text = "[P1] Preserve the full requirements. " + "A" * 900 + " FINAL_ACCEPTANCE: exact source."
    proposal = service.preview({"action_kind": "todo.update", "summary": "Save complete requirements",
        "idempotency_key": "source-bound-edit", "context": {"kind": "todo", "goal_id": "goal-a", "todo_id": todo_id},
        "normalized_parameters": {"goal_id": "goal-a", "todo_id": todo_id, "agent_id": "agent-a",
            "operation": "edit", "text": text, "review_basis": service._canonical_update_basis("goal-a")}})
    assert cli("task-lease", "inspect")["lease"] == lease
    assert service.apply(proposal["proposal_id"])["proposal"]["status"] == "applied"
    # Requirements prose is the existing administrative copy edit. It must not
    # impersonate a scope/repository revision or retire an admitted execution.
    after = cli("task-lease", "inspect")
    assert after["active"] and after["lease"] == lease
    assert cli("todo", "list")["todo"]["text"] == text
    service.apply(proposal["proposal_id"])
    assert cli("task-lease", "inspect") == after


@pytest.mark.parametrize("retained", ["active", "released"])
def test_cli_revises_requirements_without_a_release_acquire_dead_end(journey, retained):
    cli, _, _, _ = journey
    lease = cli("task-lease", "acquire", "--owner", "agent-a", "--idempotency-key", "original")["lease"]
    if retained == "released":
        cli("task-lease", "release", "--owner", "agent-a", "--idempotency-key", "original",
            "--expected-version", str(lease["version"]))
    revision = ("todo", "update", "--agent-id", "agent-a", "--required-write-scope", "src/**",
        "--required-capability", "filesystem_write", "--update-operation-id", "revise-once")
    if retained == "active":
        revision += ("--task-lease-idempotency-key", "original", "--task-lease-expected-version", str(lease["version"]))
    before = cli("task-lease", "inspect")["lease"]
    assert cli(*revision, "--dry-run")["status"] == "planned"
    assert cli("task-lease", "inspect")["lease"] == before
    applied = cli(*revision)
    assert applied["work_requirements_transition"]["execution_authority_granted"] is False
    assert cli(*revision)["status"] == "replayed"
    todo = cli("todo", "list")["todo"]
    assert todo["required_write_scopes"] == ["src/**"]
    assert todo["required_capabilities"] == ["filesystem_write"]
    retired = cli("task-lease", "inspect")["lease"]
    assert retired["status"] == "released" and retired["version"] == lease["version"]
    stale = cli("todo", "update", "--agent-id", "agent-a", "--note", "Old execution proof",
        "--task-lease-idempotency-key", "original", "--task-lease-expected-version", str(lease["version"]), ok=False)
    assert stale["ok"] is False
    fresh = cli("task-lease", "acquire", "--owner", "agent-a", "--idempotency-key", "revised",
        "--write-scope", "src/**")["lease"]
    assert fresh["version"] == lease["version"] + 1
    assert fresh["write_scopes"] == ["src/**"]


def test_cli_repository_revision_preserves_frozen_history_and_acquires_the_new_identity(journey):
    cli, _, _, _ = journey
    cli("todo", "update", "--agent-id", "agent-a", "--task-repository", "git:github.com/example/original")
    lease = cli("task-lease", "acquire", "--owner", "agent-a", "--idempotency-key", "original")["lease"]
    cli("todo", "update", "--agent-id", "agent-a", "--task-repository", "git:github.com/example/revised")
    retained = cli("task-lease", "inspect")["lease"]
    assert retained["status"] == "released" and retained["write_repository"] == "git:github.com/example/original"
    # Correcting a declaration must leave ordinary task management usable.
    # None of these operations starts a new execution or rewrites its history.
    for args in [
        ("--note", "Continue after the repository correction"),
        ("--required-write-scope", "tests/**"),
        ("--status", "blocked", "--reason", "Owner paused"),
        ("--status", "open", "--reason", "Owner resumed"),
        ("--status", "deferred", "--reason", "Wait", "--resume-when", "resume_at:2099-01-01T00:00:00Z"),
        ("--status", "open", "--reason", "Resume deferred work"),
        ("--task-repository", "git:github.com/example/corrected"),
    ]:
        assert cli("todo", "update", "--agent-id", "agent-a", *args)["ok"]
        assert cli("task-lease", "inspect")["lease"] == retained
    refused = cli("todo", "update", "--agent-id", "agent-a", "--note", "Old proof cannot execute",
        "--task-lease-idempotency-key", "original", "--task-lease-expected-version", str(lease["version"]), ok=False)
    assert refused["ok"] is False
    assert cli("task-lease", "inspect")["lease"] == retained
    fresh = cli("task-lease", "acquire", "--owner", "agent-a", "--idempotency-key", "revised")["lease"]
    assert fresh["version"] == lease["version"] + 1
    assert fresh["write_repository"] == "git:github.com/example/corrected"
