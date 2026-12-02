"""Independent delegation uses the canonical Todo's own validation contract."""

from hashlib import sha256
import json
import subprocess
import sys

import pytest

from loopx.control_plane.goals.acceptance import (
    configure_goal_acceptance,
    inspect_goal_acceptance,
    validation_effect_files_current,
)
from loopx.control_plane.turn_driver.journal_store import load_turn_journal, turn_journal_path
from test_delegation_cli import cli
from test_local_delegation import brief, demo, service as delegation_service, wait

service = delegation_service


@pytest.mark.parametrize("source", ["goal_acceptance", "todo_validation"])
def test_other_task_commit_during_checks_preserves_current_task_evidence(service, monkeypatch, source):
    """A peer's real canonical commit cannot invalidate a stable scoped check."""
    from loopx.control_plane.collaboration import delegation_validation

    root, runner = service
    if source == "todo_validation":
        independent_binding(service)
    else:
        basis = inspect_goal_acceptance(registry_path=runner.registry, goal_id=runner.goal_id,
                                        runtime_root=str(runner.root))
        document = basis["contract"]
        document["scope"] = {"kind": "selected_work", "todo_ids": ["todo_analyst-initial"]}
        document["bindings"] = [row for row in document["bindings"]
                                if row["todo_id"] == "todo_analyst-initial"]
        configure_goal_acceptance(registry_path=runner.registry, goal_id=runner.goal_id,
            runtime_root=str(runner.root), document=document,
            expected_provider_revision=basis["provider_revision"], execute=True)
    binding = runner.binding("analysis", require_active=True)
    before = delegation_validation.capture(runner, binding)
    execute = delegation_validation.run_goal_acceptance_validation_effect
    commits = []

    def checked_with_peer_progress(**kwargs):
        result = execute(**kwargs)  # Real configured validator, not a supplied pass.
        assert result["passed"]
        if not commits:
            committed = demo.cli(root, "todo", "add", "--goal-id", runner.goal_id, "--role", "agent",
                                 "--text", "Review an unrelated result", "--claimed-by", "reviewer")
            assert committed["ok"], committed
            commits.append(committed["todo_id"])
        return result

    monkeypatch.setattr(delegation_validation, "run_goal_acceptance_validation_effect", checked_with_peer_progress)
    validated = runner._validate(binding)
    after = delegation_validation.capture(runner, binding)
    assert before["basis"]["provider_revision"] != after["basis"]["provider_revision"]
    assert before["basis"]["todo"] == after["basis"]["todo"]
    assert commits[0] != binding["todo_id"]
    assert validated["plan"]["source"] == source
    assert before["plan"] == after["plan"] and before["files_current"] and after["files_current"]
    assert not after["basis"]["todo"]["done"]
    assert not (root / "analyst/initial/host-invocations").exists()


def independent_binding(service, *, declared=True, task_repository=None, validation_argv=None):
    root, runner = service
    basis = inspect_goal_acceptance(registry_path=runner.registry, goal_id=runner.goal_id,
                                    runtime_root=str(runner.root))
    document = basis["contract"]
    document["scope"] = {"kind": "selected_work", "todo_ids": ["todo_reviewer-initial"]}
    document["bindings"] = [row for row in document["bindings"]
                            if row["todo_id"] == "todo_reviewer-initial"]
    configured = configure_goal_acceptance(registry_path=runner.registry, goal_id=runner.goal_id,
        runtime_root=str(runner.root), document=document,
        expected_provider_revision=basis["provider_revision"], execute=True)
    assert configured["status"] == "applied"
    args = ["todo", "add", "--goal-id", runner.goal_id, "--role", "agent",
            "--text", "Independently validate the assigned artifact", "--claimed-by", "analyst"]
    if task_repository is not None:
        args += ["--task-repository", task_repository]
    if declared:
        args += ["--validation-command-json", json.dumps(validation_argv or [
            sys.executable, "validation/acceptance.py", str(root), "analyst", "initial"])]
    created = demo.cli(root, *args)
    todo_id = created["todo_id"]
    config = json.loads(runner.config.read_text())
    config["bindings"][0]["todo_id"] = todo_id
    runner.config.write_text(json.dumps(config))
    return todo_id


@pytest.mark.parametrize("change", ["note", "text", "claim"])
def test_current_task_observation_isolated_but_work_and_claim_changes_reject(service, monkeypatch, change):
    from loopx.control_plane.collaboration import delegation_validation
    from loopx.control_plane.todos.provider_update import update_canonical_todo_if_promoted

    root, runner = service
    todo_id = independent_binding(service)
    binding = runner.binding("analysis", require_active=True)
    execute = delegation_validation.run_goal_acceptance_validation_effect

    def checked_with_task_change(**kwargs):
        result = execute(**kwargs)
        assert result["passed"]
        updated = update_canonical_todo_if_promoted(
            registry_path=runner.registry, runtime_root=runner.root, goal_id=runner.goal_id,
            todo_id=todo_id, actor_agent_id="analyst", role="agent", dry_run=False,
            text="Validate a different requested result" if change == "text" else None,
            note="Current progress observation" if change == "note" else None,
            planning_intent={"claimed_by": "reviewer"} if change == "claim" else None,
        )
        assert updated["status"] == "applied", updated
        return result

    monkeypatch.setattr(delegation_validation, "run_goal_acceptance_validation_effect", checked_with_task_change)
    if change == "note":
        assert runner._validate(binding)["plan"]["source"] == "todo_validation"
    else:
        with pytest.raises(ValueError, match="task acceptance changed during validation"):
            runner._validate(binding)
    current = demo.canonical_tasks(root)[todo_id]
    field = {"note": "note", "text": "text", "claim": "claimed_by"}[change]
    assert current[field] == {"note": "Current progress observation", "text": "[P1] Validate a different requested result",
                              "claim": "reviewer"}[change]
    assert not current["done"]
    assert not (root / "analyst/initial/host-invocations").exists()


def test_independent_validator_qualifies_preflight_without_owner_rebinding(service):
    todo_id = independent_binding(service)
    status, check = cli(service[1], "inspect", "--binding-id", "analysis")
    assert status == 0, check
    assert check["state"] == "runtime_unverified", check
    assert check["acceptance_ready"] and check["turn_eligible"]
    assert check["binding"]["todo_id"] == todo_id
    assert not any(check["effects"].values())


def test_cross_repository_validator_uses_verified_binding_worktree(service):
    root, runner = service
    repository = root / "separate-repository"
    repository.mkdir()

    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(repository), "-c", "user.name=Fixture",
                        "-c", "user.email=fixture@example.invalid", *args],
                       check=True, capture_output=True)

    git("init", "-b", "main")
    (repository / "validator.marker").write_text("ok")
    (repository / ".gitignore").write_text(".local/\n")
    git("add", "validator.marker", ".gitignore")
    git("commit", "-m", "Fixture validator")
    task_repository = "https://example.invalid/synthetic/worker.git"
    git("remote", "add", "origin", task_repository)
    workspace = root / "separate-worker"
    git("worktree", "add", "--detach", str(workspace), "HEAD")
    todo_id = independent_binding(
        service, task_repository=task_repository,
        validation_argv=[sys.executable, "-c",
                         "from pathlib import Path; p = Path('validator.marker'); "
                         "assert p.read_text() == 'ok'; "
                         "p.write_text('changed') if Path('.local/mutate').exists() else None"],
    )
    config = json.loads(runner.config.read_text())
    config["bindings"][0]["workspace"] = str(workspace)
    runner.config.write_text(json.dumps(config))

    binding = runner.binding("analysis", require_active=True)
    result = runner._validate(binding)
    assert result["plan"]["source"] == "todo_validation"
    assert result["delivery_workspace"]["workspace_kind"] == "independent_git_worktree"
    assert result["basis"]["todo"]["todo_id"] == todo_id
    pinned = [{"task_repository": result["basis"]["todo"]["task_repository"],
               "validation_label": "worker marker", "validation_files": [{
                   "path": "validator.marker",
                   "sha256": sha256((workspace / "validator.marker").read_bytes()).hexdigest(),
               }]}]
    assert not validation_effect_files_current(
        effects=pinned, registry_path=runner.registry, goal_id=runner.goal_id)
    assert validation_effect_files_current(
        effects=pinned, registry_path=runner.registry, goal_id=runner.goal_id,
        delivery_workspace=result["delivery_workspace"], validation_workspace_path=workspace)

    (workspace / ".local").mkdir()
    (workspace / ".local" / "mutate").touch()
    with pytest.raises(ValueError, match="changed during validation"):
        runner._validate(binding)
    (workspace / "validator.marker").write_text("ok")
    (workspace / ".local" / "mutate").unlink()

    (workspace / "validator.marker").write_text("changed")
    with pytest.raises(ValueError, match="acceptance rejected"):
        runner._validate(binding)


@pytest.mark.parametrize("extra_file", [None, "DELEGATION.json", "unrelated.txt"])
def test_native_validator_retires_only_its_exact_host_input(service, monkeypatch, extra_file):
    root, runner = service
    repository = root / "validation-repository"
    repository.mkdir()
    def git(*args):
        subprocess.run(["git", "-C", str(repository), "-c", "user.name=Fixture",
                        "-c", "user.email=fixture@example.invalid", *args],
                       check=True, capture_output=True)
    git("init", "-b", "main")
    (repository / "marker").write_text("ok")
    git("add", "marker")
    git("commit", "-m", "Validation fixture")
    remote = "https://example.invalid/synthetic/validation.git"
    git("remote", "add", "origin", remote)
    workspace = root / "validation-worker"
    git("worktree", "add", "--detach", str(workspace), "HEAD")
    independent_binding(service, task_repository=remote,
                        validation_argv=[sys.executable, "-c",
                                         "from pathlib import Path; assert Path('marker').read_text() == 'ok'"])
    config = json.loads(runner.config.read_text())
    config["bindings"][0]["workspace"] = str(workspace)
    runner.config.write_text(json.dumps(config))
    monkeypatch.setattr(runner, "_spawn", lambda _: None)
    runner.start("analysis", "validator-host-input", brief())
    row = json.loads(runner.path("validator-host-input").read_text())
    binding = runner.binding("analysis")
    runner._write_delegation_bootstrap(row, binding)
    if extra_file:
        (workspace / extra_file).write_text("Caller-owned content")
    arguments = runner._execution_arguments(binding, "validator-host-input")
    argv = json.loads(arguments[arguments.index("--validation-command-json") + 1])
    result = subprocess.run(argv, cwd=workspace, capture_output=True, text=True, timeout=30)
    assert (result.returncode == 0) is (extra_file is None), result.stderr
    assert (workspace / "marker").read_text() == "ok"
    if extra_file:
        assert (workspace / extra_file).read_text() == "Caller-owned content"
    else:
        assert not (workspace / "DELEGATION.json").exists()
    assert not demo.canonical_tasks(root)[binding["todo_id"]]["done"]


@pytest.mark.parametrize("handoff_mode", ["soft_claim", "hard_lease"])
def test_independent_result_reconnects_and_revalidates_without_goal_binding(service, monkeypatch, handoff_mode):
    root, runner = service
    if handoff_mode == "hard_lease":
        for task_id, task in demo.canonical_tasks(root).items():
            demo.cli(root, "todo", "update", "--goal-id", runner.goal_id,
                     "--todo-id", task_id, "--agent-id", task["claimed_by"], "--clear-claim")
        changed = demo.cli(root, "handoff-mode", "set", "--goal-id", runner.goal_id,
                           "--mode", "hard_lease")
        assert changed["ok"], changed
    todo_id = independent_binding(service)
    monkeypatch.setattr(runner, "_spawn", lambda _: None)
    complete = runner._complete_delegated_todo
    journals = []

    def complete_after_validation(row, binding):
        assert row["status"] == "turn_returned"
        path = turn_journal_path(runner.root, goal_id=runner.goal_id, turn_key=row["turn_key"])
        before = load_turn_journal(path)
        assert before["status"] == "in_progress"
        assert before["task_validation"]["status"] == "passed"
        assert before["completed_phases"] == ["host_execute", "typed_result", "validation"]
        assert not demo.canonical_tasks(root)[todo_id]["done"]

        premature = runner._run_turn_once(
            runner.path("independent-1"), row, binding, "--resume-turn-key", row["turn_key"],
        )
        assert premature["status"] == "in_progress", premature
        assert premature["resume_turn_key"] == row["turn_key"]
        assert not any(premature["effects"].values())
        retained = load_turn_journal(path)
        assert retained["status"] == "in_progress"
        assert retained["task_validation"] == before["task_validation"]
        assert retained["completed_phases"] == before["completed_phases"]
        assert not demo.canonical_tasks(root)[todo_id]["done"]

        journals.append(path)
        complete(row, binding)

    monkeypatch.setattr(runner, "_complete_delegated_todo", complete_after_validation)
    runner.start("analysis", "independent-1", brief())
    runner.execute("independent-1")
    result = wait(runner, "independent-1")
    assert result["status"] == "accepted", result
    assert demo.canonical_tasks(root)[todo_id]["done"]
    assert demo.canonical_tasks(root)[todo_id]["completion_continuation"] == "active_goal"
    assert not demo.canonical_tasks(root)["todo_reviewer-initial"]["done"]
    assert (root / "analyst" / "initial" / "host-invocations").read_text() == "1"
    assert len(journals) == 1
    settled = load_turn_journal(journals[0])
    assert settled["status"] == "committed" and settled["host_attempt_count"] == 1
    settlement_steps = [receipt["step_kind"] for receipt in settled["settlement_result"]["receipts"]]
    assert settlement_steps.count("durable_writeback") == settlement_steps.count("quota_spend") == 1
    assert runner.read("independent-1")["artifacts"][0]["sha256"]
    runner.resume("independent-1")
    assert (root / "analyst" / "initial" / "host-invocations").read_text() == "1"
    (root / "analyst" / "initial" / "output.json").write_text("{}")
    with pytest.raises(ValueError, match="acceptance rejected"):
        runner.read("independent-1")


def test_missing_independent_validator_cannot_launch(service, monkeypatch):
    root, runner = service
    independent_binding(service, declared=False)
    status, check = cli(runner, "inspect", "--binding-id", "analysis")
    assert status == 0 and check["state"] == "acceptance_unavailable", check
    monkeypatch.setattr(runner, "_spawn", lambda _: None)
    runner.start("analysis", "unvalidated-1", brief())
    runner.execute("unvalidated-1")
    assert runner.read("unvalidated-1")["status"] == "rejected"
    assert not (root / "analyst" / "initial" / "host-invocations").exists()


def test_passing_todo_validator_cannot_waive_failing_owner_criteria(service):
    root, runner = service
    todo_id = independent_binding(service)
    assert runner._validate(runner.binding("analysis", require_active=True))["plan"]["source"] == "todo_validation"
    basis = inspect_goal_acceptance(registry_path=runner.registry, goal_id=runner.goal_id,
                                    runtime_root=str(runner.root))
    document = basis["contract"]
    document["scope"]["todo_ids"].append(todo_id)
    document["bindings"].append({"todo_id": todo_id, "criterion_ids": ["analyst-initial"]})
    for criterion in document["criteria"]:
        if criterion["id"] == "analyst-initial":
            criterion["validation_argv"] = [sys.executable, "-c", "raise SystemExit(1)"]
    configured = configure_goal_acceptance(registry_path=runner.registry, goal_id=runner.goal_id,
        runtime_root=str(runner.root), document=document,
        expected_provider_revision=basis["provider_revision"], execute=True)
    assert configured["status"] == "applied"
    with pytest.raises(ValueError, match="acceptance rejected"):
        runner._validate(runner.binding("analysis", require_active=True))
    assert not demo.canonical_tasks(root)[todo_id]["done"]
    assert not (root / "analyst" / "initial" / "host-invocations").exists()


def test_selected_unbound_work_cannot_fall_back_to_its_own_validator(service, monkeypatch):
    root, runner = service
    todo_id = independent_binding(service)
    basis = inspect_goal_acceptance(registry_path=runner.registry, goal_id=runner.goal_id,
                                    runtime_root=str(runner.root))
    document = basis["contract"]
    document["scope"]["todo_ids"].append(todo_id)
    configure_goal_acceptance(registry_path=runner.registry, goal_id=runner.goal_id,
        runtime_root=str(runner.root), document=document,
        expected_provider_revision=basis["provider_revision"], execute=True)
    status, check = cli(runner, "inspect", "--binding-id", "analysis")
    assert status == 0 and not check["acceptance_ready"], check
    assert "goal_acceptance_unbound" in check["authority_reason"]
    monkeypatch.setattr(runner, "_spawn", lambda _: None)
    runner.start("analysis", "selected-unbound", brief())
    runner.execute("selected-unbound")
    assert runner.read("selected-unbound")["status"] == "rejected"
    assert not (root / "analyst" / "initial" / "host-invocations").exists()


def test_team_consumes_only_current_exact_owner_oracle_receipt(service, monkeypatch):
    from pathlib import Path
    from loopx.control_plane.goals.acceptance import verify_goal_acceptance

    root, runner = service
    monkeypatch.setattr(runner, "_spawn", lambda _: None)
    runner.start("analysis", "oracle-1", brief())
    runner.execute("oracle-1")
    assert wait(runner, "oracle-1")["status"] == "accepted"
    binding = runner.binding("analysis", require_active=True)
    workspace = Path(binding["workspace"])
    # An owner explicitly selects this real project workspace. The public API
    # cannot nominate an arbitrary path or manufacture a checker result.
    registry = json.loads(runner.registry.read_text())
    next(row for row in registry["goals"] if row["id"] == runner.goal_id)["repo"] = str(workspace)
    runner.registry.write_text(json.dumps(registry))
    (workspace / "expected.json").write_bytes((workspace / "output.json").read_bytes())
    checker = workspace / "check.py"
    checker.write_text("from pathlib import Path\nassert Path('output.json').read_bytes() == Path('expected.json').read_bytes()\n")
    basis = inspect_goal_acceptance(registry_path=runner.registry, runtime_root=str(runner.root), goal_id=runner.goal_id)
    document = {"scope": {"kind": "selected_work", "todo_ids": [binding["todo_id"]]}, "objective": "Check this execution's exact result",
        "non_goals": [], "bindings": [{"todo_id": binding["todo_id"], "criterion_ids": ["oracle"]}], "criteria": [{
            "id": "oracle", "description": "Owner-approved expected result", "validation_argv": [sys.executable, "check.py"],
            "validation_timeout_seconds": 5, "validation_files": [{"path": "check.py", "sha256": sha256(checker.read_bytes()).hexdigest()}],
            "oracle": {"kind": "owner_pinned_oracle", "source_id": "expected-result", "input_refs": ["expected.json"], "output_refs": ["output.json"]}}]}
    configure_goal_acceptance(registry_path=runner.registry, runtime_root=str(runner.root), goal_id=runner.goal_id,
        document=document, expected_provider_revision=basis["provider_revision"], execute=True)
    before = runner.read("oracle-1")
    assert before["validation"].get("oracle_checks") == []
    checked = verify_goal_acceptance(registry_path=runner.registry, runtime_root=str(runner.root), goal_id=runner.goal_id, execute=True)
    assert checked["checks_passed"] is True
    current = runner.read("oracle-1")
    evidence = current["validation"]["oracle_checks"][0]
    assert evidence["source_id"] == "expected-result"
    assert evidence["output_versions"] == [{"ref": "output.json", "sha256": current["artifacts"][0]["sha256"]}]
    code, cli_read = cli(runner, "read", "--operation-id", "oracle-1")
    assert code == 0 and cli_read["validation"]["oracle_checks"] == current["validation"]["oracle_checks"]
    (workspace / "expected.json").write_text("unverified source input")
    with pytest.raises(ValueError, match="acceptance rejected"):
        runner.read("oracle-1")
    assert (workspace / "host-invocations").read_text() == "1"
