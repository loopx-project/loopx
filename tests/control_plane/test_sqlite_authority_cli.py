"""Real CLI consumers with SQLite authority and no Markdown source."""
import contextlib
import hashlib
import io
import json
import os
import shutil
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from loopx.control_plane.effect_runtime import effect_runtime_result, restart_effect_runtime
from tests.control_plane.canonical_authority_fixture import (
    assert_todo_read_unchanged, initialize_canonical_authority, isolate_sqlite_runtime,
)
from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
from loopx.control_plane.coordination.coordination_state_contract import TODO_DOMAIN_READ_RECORD_SCHEMA_VERSION, TODO_DOMAIN_RECORD_FIELDS
from loopx.control_plane.coordination.local_authority_shadow_projection import canonical_bytes


@pytest.fixture(autouse=True)
def _cleanup_effect_runtime():
    yield
    restart_effect_runtime(wait_for_exit=True)


def _invoke_loopx_cli(argv: list[str], *, cwd: Path | None = None) -> tuple[int, str, str]:
    from loopx.cli import main as cli_main

    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    previous_cwd = Path.cwd() if cwd is not None else None
    try:
        if cwd is not None:
            os.chdir(cwd)
        with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
            try:
                exit_code = cli_main(argv)
            except SystemExit as exc:
                code = exc.code
                if code is None:
                    exit_code = 0
                elif isinstance(code, int):
                    exit_code = code
                else:
                    stderr_buf.write(str(code))
                    exit_code = 1
    finally:
        if previous_cwd is not None:
            os.chdir(previous_cwd)
    return (int(exit_code) if isinstance(exit_code, int) else 0), stdout_buf.getvalue(), stderr_buf.getvalue()


def test_sqlite_cli_reopens_updates_and_recovers_missing_markdown(tmp_path, monkeypatch):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    runtime, state, registry = tmp_path / "runtime", tmp_path / "state.md", tmp_path / "registry.json"
    state.write_text("# Synthetic goal\n\n## Agent Todo\n")
    registry.write_text(json.dumps({"common_runtime_root": str(runtime), "goals": [{
        "id": "sqlite-goal", "repo": str(tmp_path), "state_file": state.name,
        "coordination": {"registered_agents": ["agent-a"]},
    }]}))
    projection = build_todo_runtime_shadow_projection(goal_id="sqlite-goal", handoff_mode="soft_claim", todos=[{
        "schema_version": "todo_item_v0", "todo_id": "todo_sqlite", "role": "agent",
        "status": "open", "done": False, "text": "Original task", "archive_state": "active",
        "source_section": "Agent Todo", "index": 1, "claimed_by": "agent-a", "task_class": "advancement_task",
    }])
    for record in projection["todos"]:
        record["schema_version"] = "todo_domain_record_v0"
        record.pop("index")
        record.pop("source_section")
    projection["todo_read_model"] = {
        "schema_version": TODO_DOMAIN_READ_RECORD_SCHEMA_VERSION,
        "contract_fields": list(TODO_DOMAIN_RECORD_FIELDS),
        "todo_count": 1,
        "records_sha256": hashlib.sha256(canonical_bytes(projection["todos"])).hexdigest(),
    }
    initialize_canonical_authority(runtime, "sqlite-goal", projection, state_path=state, provider="sqlite")
    state.unlink()

    def cli(*args, expected_code=0, via_subprocess: bool = False):
        argv = ["--registry", str(registry), "--format", "json", "todo", *args, "--goal-id", "sqlite-goal"]
        if via_subprocess:
            process = subprocess.run([sys.executable, "-m", "loopx.cli", *argv],
                capture_output=True, text=True, encoding="utf-8", timeout=60)
            returncode, stdout, stderr = process.returncode, process.stdout, process.stderr
        else:
            returncode, stdout, stderr = _invoke_loopx_cli(argv)
        assert returncode == expected_code, stdout + stderr
        return json.loads(stdout)

    assert "Original task" in json.dumps(cli("list"))
    assert not state.exists()
    updated = cli("update", "--role", "agent", "--todo-id", "todo_sqlite", "--agent-id", "agent-a",
        "--text", "Updated through SQLite", via_subprocess=True)
    assert updated["source_authority"] == "sqlite_v0"
    assert updated["projection_delivery"] == "delivered", json.dumps(updated, indent=2)
    assert "Updated through SQLite" in state.read_text()
    state.unlink()
    assert "Updated through SQLite" in json.dumps(cli("list"))
    assert not state.exists()
    assert not list((runtime / "authority" / "file-v0").glob("authority-store-*.json"))
    # Native planning updates must preserve the selected provider through the
    # Python adapter, including dry-run, receipt replay and reopening a wait.
    planning = ("update", "--role", "agent", "--todo-id", "todo_sqlite", "--agent-id", "agent-a",
        "--status", "deferred", "--resume-when", "resume_at:2026-09-14T09:30:00+08:00",
        "--reason", "Await the exact scheduled instant",
        "--update-operation-id", "sqlite-planning")
    assert cli(*planning, "--dry-run")["status"] == "planned"
    assert not state.exists()
    assert cli(*planning)["source_authority"] == "sqlite_v0"
    assert cli(*planning)["status"] == "replayed"
    assert "resume_at:2026-09-14T01:30:00Z" in json.dumps(cli("list"))
    resumed = cli("update", "--role", "agent", "--todo-id", "todo_sqlite", "--agent-id", "agent-a",
        "--status", "open", "--clear-resume-when")
    assert resumed["source_authority"] == "sqlite_v0"
    state.unlink()
    databases = list((runtime / "authority" / "sqlite-v0").glob("*.sqlite"))
    assert len(databases) == 1
    databases[0].rename(databases[0].with_suffix(".saved"))
    for result in (
        cli("list", expected_code=1),
        cli("update", "--role", "agent", "--todo-id", "todo_sqlite", "--agent-id", "agent-a",
            "--text", "Must not commit", expected_code=1),
    ):
        assert result["source_authority"] == "sqlite_v0"
        assert result["error_code"] == "local_authority_provider_missing"
        assert result["legacy_fallback_used"] is False
        assert result["decision_read_from_provider"] is False
    assert not state.exists()
    assert not databases[0].exists()


@pytest.mark.parametrize("fault,reason", [
    ("selector_corrupt", "local_authority_selector_invalid"),
    ("selector_missing", "local_authority_selector_missing"),
    ("database_missing", "local_authority_provider_missing"),
    ("database_corrupt", "local_authority_provider_open_failed"),
])
def test_promotion_failure_evidence_survives_real_python_runtime(tmp_path, monkeypatch, fault, reason):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    runtime = tmp_path / "runtime"
    # Node resolves module URLs through symlinks; direct-entry detection needs
    # the same physical path in relocated installed-package test layouts.
    selector_cli = (Path(__file__).resolve().parents[2] / "loopx/control_plane/coordination/local_authority_provider.ts").resolve()
    process = subprocess.run(["node", "--no-warnings", "--experimental-strip-types", str(selector_cli),
        "--runtime-root", str(runtime), "--goal-id", "sqlite-goal", "--execute"],
        capture_output=True, text=True, timeout=45)
    assert process.returncode == 0, process.stdout + process.stderr
    marker = next((runtime / "authority").glob("provider-*.json"))
    database = next((runtime / "authority/sqlite-v0").glob("*.sqlite"))
    if fault == "selector_corrupt":
        marker.write_text("{")
    elif fault == "selector_missing":
        marker.unlink()
    elif fault == "database_missing":
        database.rename(database.with_suffix(".saved"))
    else:
        database.write_text("invalid SQLite")
    def durable_bytes():
        return {str(path.relative_to(runtime)): path.read_bytes()
                for path in runtime.rglob("*") if path.is_file()}
    before = durable_bytes()
    result = effect_runtime_result("coordination.local_authority.promote", {
        "schema_version": "loopx_local_coordination_promotion_request_v0",
        "runtime_root": str(runtime), "goal_id": "sqlite-goal", "operation_id": "promotion-negative",
        "canonical_authority": "sqlite_v0",
        "expected_shadow_provider_revision": "file:synthetic:1",
        "expected_shadow_projection_sha256": "a" * 64, "minimum_operations": 1,
        "required_event_kinds": ["todo_claim"], "writer_fence": {
            "schema_version": "loopx_legacy_coordination_writer_fence_v0", "state": "engaged",
            "goal_id": "sqlite-goal", "fence_id": "unverified-fence", "source_version": "state:1",
            "source_projection_sha256": "a" * 64, "expected_shadow_provider_revision": "file:synthetic:1",
        },
    })
    assert result["status"] == "failed" and result["reason_code"] == reason
    assert result["legacy_writer_fenced"] is False
    assert result["source_authority"] == (None if fault.startswith("selector") else "sqlite_v0")
    assert result["decision_read_from_provider"] is False and result["legacy_fallback_used"] is False
    assert durable_bytes() == before
    assert not list((runtime / "authority-transition").rglob("legacy-writer-fence-*.json"))


@pytest.mark.parametrize("bridge_modules_present", [True, False])
def test_new_default_goal_settles_once_and_returns_current_writes_to_file(
    tmp_path, monkeypatch, bridge_modules_present,
):
    """Join the shipped creation, ordinary work and reversible-exit owners."""
    from loopx.control_plane.effect_runtime import restart_effect_runtime

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime = tmp_path / "project", tmp_path / "runtime"
    project.mkdir()
    registry = project / ".loopx/registry.json"
    goal, agent, turn = "trial-goal", "trial-agent", "trial-turn"
    package = Path(os.environ.get("LOOPX_COLD_IMPORT_PACKAGE", str(Path(__file__).resolve().parents[2] / "loopx")))
    receiver = tmp_path / "receiver"
    shutil.copytree(package, receiver / "loopx", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    assert not (
        receiver / "loopx/control_plane/coordination/runtime_shadow_writer_adapter.py"
    ).exists()
    if not bridge_modules_present:
        for name in ("runtime_shadow.py", "local_authority_shadow_adapter.py",
                     "local_authority_shadow_outbox.py"):
            (receiver / "loopx/control_plane/coordination" / name).unlink()
    # Isolated interpreter, real full entrypoint, and verified copied-package
    # provenance on every command; no fallback to the test runner's checkout.
    entry = (
        f"import sys; sys.path.insert(0, {str(receiver)!r}); import loopx; "
        f"assert loopx.__file__ == {str(receiver / 'loopx/__init__.py')!r}; "
        "from loopx.entrypoint import main; raise SystemExit(main())"
    )

    def command(*args, expected_code=0):
        result = subprocess.run(
            [sys.executable, "-I", "-c", entry, "--registry", str(registry),
             "--runtime-root", str(runtime), "--format", "json", *args],
            cwd=project, capture_output=True, text=True, encoding="utf-8", timeout=90,
        )
        assert result.returncode == expected_code, result.stdout + result.stderr
        return json.loads(result.stdout)

    def todos():
        return command("todo", "list", "--goal-id", goal)

    try:
        created = command("bootstrap", "--project", str(project), "--goal-id", goal,
                          "--objective", "Validate reversible ordinary work", "--no-global-sync")
        assert created["storage_selection"]["provider"] == "sqlite"
        assert created["storage_selection"]["handoff_mode"] == "hard_lease"
        command("configure-goal", "--goal-id", goal, "--registered-agent", agent,
                "--quota-compute", "1", "--execute")
        task = command("todo", "add", "--goal-id", goal, "--role", "agent",
                       "--claimed-by", agent, "--text", "Check ordinary work",
                       "--priority", "P1", "--task-class", "advancement_task",
                       "--action-kind", "validate", "--note", "Retain exact metadata",
                       "--operation-id", "trial-create-todo")
        todo = task["todo_id"]
        lease = command("task-lease", "acquire", "--goal-id", goal, "--todo-id", todo,
                        "--owner", agent, "--idempotency-key", "trial-work")
        proof = ["--task-lease-idempotency-key", "trial-work",
                 "--task-lease-expected-version", str(lease["lease"]["version"])]
        guard_args = ["quota", "should-run", "--context-delivery", "off",
                      "--goal-id", goal, "--agent-id", agent,
                      "--todo-id", todo, "--codex-app", "--turn-instance-id", turn,
                      ]
        guard = command(*guard_args)
        assert guard["normal_delivery_allowed"] is True
        identity = guard["heartbeat_receipt"]["settlement_identity"]
        update = ["todo", "update", "--goal-id", goal, "--todo-id", todo,
                  "--agent-id", agent, "--note", "Validated ordinary work; retain on exit",
                  "--update-operation-id", "trial-update", *proof]
        assert command(*update)["source_authority"] == "sqlite_v0"
        refresh_args = ["refresh-state", "--goal-id", goal, "--agent-id", agent,
                        "--todo-id", todo, "--turn-instance-id", turn, *proof,
                        "--classification", "validated_progress", "--delivery-batch-scale", "test_only",
                        "--delivery-outcome", "outcome_progress", "--no-global-sync", "--suppress-external-sinks",
                        "--vision-state", "vision_on_track", "--vision-summary", "Continue reversible qualification.",
                        "--vision-acceptance", "Preserve later writes and exact once-only settlement."]
        refresh = command(*refresh_args)
        # Consume the original owner-generated continuation, not reconstructed spend flags.
        spend_args = shlex.split(refresh["settlement_owed"]["command"])[1:]
        spent = command(*spend_args)
        assert spent["settlement_progress"]["state"] == "settled"
        restart_effect_runtime()
        assert command(*update)["status"] == "replayed"
        replay = command(*spend_args)
        assert replay["idempotent_replay"] is True and replay["appended"] is False
        settled = command(*guard_args)
        assert settled["heartbeat_receipt"]["settlement_identity"] == identity
        assert settled["normal_delivery_allowed"] is False
        assert settled["interaction_contract"]["cli_channel"]["spend_after_validation"] is False
        # Pausing turns is not lease settlement; exit must refuse the live grant.
        command("configure-goal", "--goal-id", goal, "--quota-compute", "0", "--execute")
        refused_plan = tmp_path / "unsettled-exit-plan.json"
        before_refusal = todos()
        refusal = command("authority-archive", "plan-migration", "--goal-id", goal,
                          "--provider", "file", "--plan", str(refused_plan), expected_code=1)
        assert "settled task leases" in refusal["reason"]
        assert not refused_plan.exists()
        # The projection envelope records when each read happened; the refused
        # exit must leave every other read fact unchanged.
        assert_todo_read_unchanged(todos(), before_refusal)
        command("task-lease", "release", "--goal-id", goal, "--todo-id", todo,
                "--owner", agent, "--idempotency-key", "trial-work",
                "--expected-version", str(lease["lease"]["version"]))
        before_exit = todos()
        assert before_exit["authority_read"]["source_authority"] == "sqlite_v0"
        assert before_exit["authority_read"]["legacy_fallback_used"] is False
        rows = before_exit["todos"]
        assert len(rows) == 1 and rows[0]["todo_id"] == todo
        assert rows[0]["note"] == "Validated ordinary work; retain on exit"
        assert rows[0]["claimed_by"] == agent and rows[0]["priority"] == "P1"

        plan = tmp_path / "current-exit-plan.json"
        preview = command("authority-archive", "plan-migration", "--goal-id", goal,
                          "--provider", "file", "--plan", str(plan))
        apply = ["authority-archive", "migrate", "--goal-id", goal, "--plan", str(plan),
                 "--plan-sha256", preview["plan_sha256"], "--execute"]
        command(*apply)
        restart_effect_runtime()
        assert command(*apply)["status"] == "already_applied"
        returned = todos()
        assert returned["authority_read"]["source_authority"] == "file_v0"
        assert returned["authority_read"]["legacy_fallback_used"] is False
        assert returned["todos"] == rows
        # Restore the reviewed prior quota after readback, so a paused lane
        # cannot conceal a lost settlement behind quota_skip.
        command("configure-goal", "--goal-id", goal, "--quota-compute", "1", "--execute")
        after_exit = command(*guard_args)
        assert after_exit["effective_action"] == "heartbeat_settled_skip"
        assert after_exit["heartbeat_receipt"]["settlement_identity"] == identity
        assert after_exit["interaction_contract"]["cli_channel"]["spend_after_validation"] is False
        runs = [json.loads(line) for line in
                (runtime / "goals" / goal / "runs/index.jsonl").read_text().splitlines()]
        assert sum(row.get("classification") == "quota_slot_spent" for row in runs) == 1
        assert sum(row.get("classification") == "validated_progress" for row in runs) == 1
    finally:
        restart_effect_runtime()


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_installed_ordinary_lifecycle_keeps_archived_work_and_receipts_on_exit(
    tmp_path, monkeypatch, provider,
):
    """Use one ordinary command journey for the candidate and File control.

    This is bounded synthetic qualification, not elapsed usage or a model Turn.
    A historical add/update/terminal retry must not resurrect archived work,
    repeat settlement or replace newer metadata after a provider conversion.
    """
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    project, runtime = tmp_path / "project", tmp_path / "runtime"
    project.mkdir()
    registry = project / ".loopx/registry.json"
    goal, agent, turn = "ordinary-lifecycle", "trial-agent", "ordinary-turn"
    package = Path(os.environ.get("LOOPX_COLD_IMPORT_PACKAGE", str(Path(__file__).resolve().parents[2] / "loopx")))
    receiver = tmp_path / "receiver"
    shutil.copytree(package, receiver / "loopx", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    entry = (
        f"import sys; sys.path.insert(0, {str(receiver)!r}); import loopx; "
        f"assert loopx.__file__ == {str(receiver / 'loopx/__init__.py')!r}; "
        "from loopx.entrypoint import main; raise SystemExit(main())"
    )

    def command(*args, expected_code=0):
        result = subprocess.run(
            [sys.executable, "-I", "-c", entry, "--registry", str(registry),
             "--runtime-root", str(runtime), "--format", "json", *args],
            cwd=project, capture_output=True, text=True, encoding="utf-8", timeout=90,
        )
        assert result.returncode == expected_code, result.stdout + result.stderr
        payload = json.loads(result.stdout)
        assert payload.get("ok") is (expected_code == 0), payload
        return payload

    def listed(*archived_ids):
        payload = command("todo", "list", "--goal-id", goal, "--role", "agent")
        assert not set(archived_ids).intersection(row["todo_id"] for row in payload["todos"])
        # Normal lists stay active-only; historical records require exact reads.
        for archived_id in archived_ids:
            exact = command("todo", "list", "--goal-id", goal, "--role", "agent", "--todo-id", archived_id)
            assert exact["todo"]["todo_id"] == archived_id
            payload["todos"].append(exact["todo"])
        return payload

    if provider == "file":
        config = tmp_path / "storage-defaults.json"
        config.write_text(json.dumps({"schema_version": "loopx_goal_storage_defaults_v1",
            "new_goal_provider": "file", "canonical_creation": True,
            "new_goal_handoff_mode": "hard_lease"}))
        preview = command("machine-config", "preview", "--namespace", "goal_storage", "--config-json", str(config))
        command("machine-config", "apply", "--namespace", "goal_storage", "--config-json", str(config),
                "--expected-plan-revision", str(preview["plan_revision"]), "--execute")
    created = command("bootstrap", "--project", str(project), "--goal-id", goal,
                      "--objective", "Qualify ordinary lifecycle and reversible exit", "--no-global-sync")
    assert created["storage_selection"]["provider"] == provider
    assert created["storage_selection"]["handoff_mode"] == "hard_lease"
    command("configure-goal", "--goal-id", goal, "--registered-agent", agent,
            "--quota-compute", "1", "--execute")
    add = ["todo", "add", "--goal-id", goal, "--role", "agent", "--text", "Complete a task 完整 🧭",
           "--priority", "P1", "--task-class", "advancement_task", "--action-kind", "validate",
           "--required-capability", "filesystem_read", "--operation-id", "ordinary-add"]
    todo = command(*add)["todo_id"]
    claim = ["todo", "claim", "--goal-id", goal, "--todo-id", todo, "--agent-id", agent,
             "--claimed-by", agent, "--claim-operation-id", "ordinary-claim"]
    accepted = command(*claim)
    assert accepted["execution_managed"] is True
    proof = ["--claim-operation-id", accepted["claim_operation_id"]]
    guard = ["quota", "should-run", "--context-delivery", "off", "--goal-id", goal, "--agent-id", agent,
             "--todo-id", todo, "--codex-app", "--turn-instance-id", turn,
             "--available-capability", "filesystem_read", ]
    guarded = command(*guard)
    assert guarded["normal_delivery_allowed"] is True
    lease_proof = guarded["execution_preparation"]["lease_proof"]
    lease_args = [
        "--task-lease-idempotency-key", lease_proof["idempotency_key"],
        "--task-lease-expected-version", str(lease_proof["expected_version"]),
    ]
    update = ["todo", "update", "--goal-id", goal, "--todo-id", todo, "--agent-id", agent,
              "--note", "Keep the latest note 完整 🧭", "--update-operation-id", "ordinary-update", *proof]
    command(*update)
    refreshed = command("refresh-state", "--goal-id", goal, "--agent-id", agent,
        "--todo-id", todo, "--turn-instance-id", turn, *lease_args,
        "--classification", "validated_progress",
        "--delivery-batch-scale", "test_only", "--delivery-outcome", "outcome_progress",
        "--no-global-sync", "--suppress-external-sinks", "--vision-state", "vision_on_track",
        "--vision-summary", "Continue the ordinary lifecycle.",
        "--vision-acceptance", "Retain current work and original receipts through exit.")
    spend = shlex.split(refreshed["settlement_owed"]["command"])[1:]
    assert command(*spend)["settlement_progress"]["state"] == "settled"
    complete = ["todo", "complete", "--goal-id", goal, "--todo-id", todo,
                "--agent-id", agent, "--turn-instance-id", turn,
                "--evidence", "synthetic:ordinary-lifecycle-validated", *proof]
    command(*complete)
    command(*complete, "--no-follow-up")  # Same original managed claim; no copied released proof.
    # Replanning is a normal caller, too: replace another task through its owner,
    # then retain both the archived predecessor and the new successor on exit.
    obsolete = command("todo", "add", "--goal-id", goal, "--role", "agent", "--claimed-by", agent,
                       "--text", "Replace the obsolete task", "--operation-id", "ordinary-obsolete")["todo_id"]
    other = command("task-lease", "acquire", "--goal-id", goal, "--todo-id", obsolete,
                    "--owner", agent, "--idempotency-key", "ordinary-other")
    command("todo", "supersede", "--goal-id", goal, "--todo-id", obsolete, "--agent-id", agent,
            "--reason", "Continue with the replacement", "--next-agent-todo", "Replacement remains runnable",
            "--next-claimed-by", agent, "--task-lease-idempotency-key", "ordinary-other",
            "--task-lease-expected-version", str(other["lease"]["version"]))
    command("todo", "archive-completed", "--goal-id", goal, "--max-active-done", "0", "--execute")
    before = listed(todo, obsolete)
    rows = before["todos"]
    completed = next(row for row in rows if row["todo_id"] == todo)
    assert completed["status"] == "done" and completed["archive_state"] == "archive"
    assert completed["claimed_by"] == agent and completed["priority"] == "P1"
    assert completed["note"] == "Keep the latest note 完整 🧭"
    assert completed["required_capabilities"] == ["filesystem_read"]
    predecessor = next(row for row in rows if row["todo_id"] == obsolete)
    assert predecessor["status"] == "done" and predecessor["archive_state"] == "archive"
    replacement = next(row for row in rows if row["todo_id"] in predecessor["successor_todo_ids"])
    assert replacement["status"] == "open" and replacement["claimed_by"] == agent
    assert before["authority_read"]["source_authority"] == f"{provider}_v0"
    command("configure-goal", "--goal-id", goal, "--quota-compute", "0", "--execute")
    target = "file" if provider == "sqlite" else "sqlite"
    plan = tmp_path / "current-exit.json"
    preview = command("authority-archive", "plan-migration", "--goal-id", goal,
                      "--provider", target, "--plan", str(plan))
    migration = ["authority-archive", "migrate", "--goal-id", goal, "--plan", str(plan),
                 "--plan-sha256", preview["plan_sha256"], "--execute"]
    command(*migration)
    assert command(*migration)["status"] == "already_applied"
    after = listed(todo, obsolete)
    assert after["authority_read"]["source_authority"] == f"{target}_v0"
    assert after["authority_read"]["legacy_fallback_used"] is False
    assert after["todos"] == rows
    # Every invocation reopens the copied package's real backend. Original
    # command identities survive conversion and cannot unarchive older state.
    for args in (add, update, complete, spend):
        command(*args)
    replayed = listed(todo, obsolete)
    assert replayed["todos"] == rows
    assert replayed["authority_read"]["provider_revision"] == after["authority_read"]["provider_revision"]
    command("configure-goal", "--goal-id", goal, "--quota-compute", "1", "--execute")
    assert command(*guard)["effective_action"] == "heartbeat_settled_skip"
    runs = [json.loads(line) for line in (runtime / "goals" / goal / "runs/index.jsonl").read_text().splitlines()]
    assert sum(row.get("classification") == "quota_slot_spent" for row in runs) == 1
    assert sum(row.get("classification") == "validated_progress" for row in runs) == 1


def test_delegation_accepted_result_shares_request_scope(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from loopx.control_plane import effect_runtime
    from loopx.control_plane.collaboration import delegation_results

    revisions: list[str | None] = []
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    target = tmp_path / "out.txt"
    target.write_text("ok", encoding="utf-8")

    class _FakeService:
        def _validate(self, binding):
            revisions.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
            return {"plan": {"ok": True}}

    monkeypatch.setattr(
        delegation_results,
        "effect_runtime_result",
        lambda method, payload, **kw: (revisions.append(effect_runtime._REQUEST_RUNTIME_REVISION.get()) or {"status": "ok"}),
    )
    out = delegation_results.accepted_result(
        _FakeService(),
        {"workspace": str(tmp_path), "output_refs": ["out.txt"]},
    )
    assert out["validation"]["status"] == "ok"
    assert len(revisions) == 2 and all(rev is not None for rev in revisions)
    assert len(set(revisions)) == 1
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None


def test_build_global_risks_shares_request_scope(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from loopx import global_risks
    from loopx.control_plane import effect_runtime

    revisions: list[str | None] = []
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    monkeypatch.setattr(
        global_risks,
        "collect_status",
        lambda **kwargs: (revisions.append(effect_runtime._REQUEST_RUNTIME_REVISION.get()) or {"ok": True}),
    )

    def _stop_risks(method, payload, **kw):
        revisions.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        raise RuntimeError("spy-stop")

    monkeypatch.setattr(global_risks, "effect_runtime_result", _stop_risks)
    monkeypatch.setattr(global_risks, "_read_host_poll_sources", lambda rp, limit: {})
    with pytest.raises(RuntimeError, match="spy-stop"):
        global_risks.build_global_risks(
            registry_path=tmp_path / "registry.json",
            runtime_root_override=None,
            agent_id="antigravity",
            time_range="24h",
            limit=10,
        )
    assert len(revisions) == 2 and all(rev is not None for rev in revisions)
    assert len(set(revisions)) == 1
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None


def test_reward_memory_configuration_summary_shares_request_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    from loopx.capabilities.reward_memory import configuration
    from loopx.control_plane import effect_runtime

    revisions: list[str | None] = []
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    monkeypatch.setattr(
        configuration,
        "operator_inbox_binding",
        lambda **kwargs: (revisions.append(effect_runtime._REQUEST_RUNTIME_REVISION.get()) or {"status": "ok"}),
    )
    monkeypatch.setattr(
        configuration,
        "effect_runtime_result",
        lambda method, payload, **kw: (revisions.append(effect_runtime._REQUEST_RUNTIME_REVISION.get()) or {"agent_bindings": []}),
    )
    summary = configuration.reward_memory_goal_configuration_summary({
        "id": "g1",
        "coordination": {"registered_agents": []},
        "control_plane": {"reward_memory": {"agent_bindings": {}}},
    })
    assert summary["agent_bindings"] == []
    assert len(revisions) == 2 and all(rev is not None for rev in revisions)
    assert len(set(revisions)) == 1
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
