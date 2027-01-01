"""The combined CLI retains exact-Turn authority, recovery and task freedom."""
from __future__ import annotations

from contextlib import contextmanager, redirect_stderr, redirect_stdout
import io
import json
import copy
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys

import pytest

from tests.control_plane.codex_checkpoint_fixture import read_cli_policy_payload
from test_quota_settlement_cli import (
    AGENT_ID, GOAL_ID, REPO_ROOT, TODO_ID, TURN_ID, _heartbeat_receipt_count, _initialize_fixture_authority,
    _run_cli as _run_cli_subprocess, _run_generated_cli as _run_generated_cli_subprocess,
    _spend_run_count, _write_fixture,
)

pytestmark = pytest.mark.usefixtures("shared_module_sqlite_runtime")


def _advance_lock_clock(patch, *, limit, on_poll=None):
    """Advance a second per poll without changing wall time or lock ownership."""
    from types import SimpleNamespace

    from loopx import file_lock

    elapsed = 0

    def poll(_interval):
        nonlocal elapsed
        elapsed += 1
        assert elapsed <= limit
        if on_poll is not None:
            on_poll(elapsed)

    clock = SimpleNamespace(time=file_lock.time.time, monotonic=lambda: elapsed, sleep=poll)
    patch.setattr(file_lock, "time", clock)
    return clock


@contextmanager
def _lock_peer(path: Path, *, run_index: bool = False):
    writer = """
import sys
from pathlib import Path
from loopx.file_lock import exclusive_mutation_file_lock, exclusive_run_index_lock
acquire = exclusive_run_index_lock if sys.argv[2] == "index" else exclusive_mutation_file_lock
with acquire(Path(sys.argv[1]), operation="peer"):
    print("ready", flush=True)
    sys.stdin.readline()
"""
    with subprocess.Popen(
        [sys.executable, "-c", writer, str(path), "index" if run_index else "maintenance"],
        cwd=REPO_ROOT, env={**os.environ, "PYTHONPATH": str(REPO_ROOT)},
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    ) as peer:
        assert peer.stdout and peer.stdout.readline().strip() == "ready"
        yield peer


def _invoke_loopx_entrypoint(argv: list[str], *, cwd: Path) -> tuple[int, str]:
    from loopx.entrypoint import main as loopx_entrypoint_main

    stdout = io.StringIO()
    stderr = io.StringIO()
    previous = Path.cwd()
    os.chdir(cwd)
    try:
        with redirect_stdout(stdout), redirect_stderr(stderr):
            try:
                rc = loopx_entrypoint_main(argv)
            except SystemExit as exc:
                rc = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
    finally:
        os.chdir(previous)
    return rc, stdout.getvalue()


def _run_cli(
    registry_path: Path,
    runtime: Path,
    *args: str,
    cwd: Path = REPO_ROOT,
    raw_guard: bool = True,
    via_subprocess: bool = False,
) -> tuple[int, dict]:
    if via_subprocess:
        return _run_cli_subprocess(registry_path, runtime, *args, cwd=cwd, raw_guard=raw_guard)
    if raw_guard and args[:2] == ("quota", "should-run") and "--context-delivery" not in args:
        args = (*args, "--context-delivery", "off")
    argv = ["--registry", str(registry_path), "--runtime-root", str(runtime), "--format", "json", *args]
    rc, stdout = _invoke_loopx_entrypoint(argv, cwd=cwd)
    return rc, json.loads(stdout)


def _run_generated_cli(
    command: str,
    *,
    registry_path: Path,
    cwd: Path = REPO_ROOT,
    via_subprocess: bool = False,
) -> tuple[int, dict]:
    if via_subprocess:
        return _run_generated_cli_subprocess(command, registry_path=registry_path, cwd=cwd)
    argv = shlex.split(command)
    assert argv[0] in {"loopx", str(Path(sys.executable).parent / "loopx")}
    if "--registry" not in argv:
        argv[1:1] = ["--registry", str(registry_path)]
    rc, stdout = _invoke_loopx_entrypoint(argv[1:], cwd=cwd)
    return rc, read_cli_policy_payload(stdout, returncode=rc)


def _ready_settlement_guard(tmp_path, monkeypatch, project, runtime, registry, progressive, *, claim_after_guard,
                            complete=False):
    from test_codex_context_lifecycle import setup

    journal = tmp_path / "journal"
    journal.mkdir(mode=0o700)
    setup(journal, monkeypatch)
    binding = ["--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", TODO_ID]
    host = ["--codex-app"]
    if complete:
        host = ["--runtime-profile", "generic_cli"]
        monkeypatch.setenv("LOOPX_CONTEXT_DELIVERY", "on")
        monkeypatch.setenv("LOOPX_EXECUTION_MODE", "heartbeat")
        monkeypatch.setenv("LOOPX_PHASE_DEADLINE_EPOCH", "9876543210.125")

    def guard(directory):
        rc, nav = _run_cli(registry, runtime, "quota", "should-run", *host, *binding,
            "--turn-instance-id", TURN_ID, "--context-delivery", progressive, "--decision-output-dir", str(directory),
            "--codex-context-dir", str(journal), cwd=project)
        assert rc == 0 and nav["ok"], nav
        saved = json.loads((directory / "decision.json").read_bytes())
        if complete:
            from loopx.control_plane.quota.turn_envelope import assert_complete_turn_decision

            assert saved["schema_version"] == "loopx_turn_envelope_v1"
            assert_complete_turn_decision(saved)
            assert "9876543210.125" not in json.dumps(saved)
            assert saved["goal_boundary"]["stop_condition"]
        return nav, saved

    if claim_after_guard:
        _, before = guard(tmp_path / "before-claim")
        cli = before["interaction_contract"]["cli_channel"]
        assert cli["execution_preparation"]["state"] == "claim_required"
        assert not before["normal_delivery_allowed"]
        assert (cli.get("settlement_plan") or {}).get("schema_version") != "quota_settlement_plan_v2"
        assert before["heartbeat_receipt"]["turn_instance_id"] == TURN_ID

    rc, claimed = _run_cli(registry, runtime, "todo", "claim", *binding, "--claimed-by", AGENT_ID, cwd=project)
    assert rc == 0, claimed
    nav, original = guard(tmp_path / "capture")
    if claim_after_guard:
        receipt = original["heartbeat_receipt"]
        assert receipt["status"] == "upgraded" and receipt["closeout_required"]
        assert receipt["turn_instance_id"] == TURN_ID and receipt.get("settlement_binding_owed") is not True
    return nav, original


@pytest.mark.parametrize(
    ("provider", "case", "complete"),
    [
        ("file", "index_busy", False),
        ("sqlite", "index_busy", False),
        ("sqlite", "index_stop", False),
        ("file", "index_release", False),
        ("sqlite", "index_release", False),
        ("sqlite", "index_committed", False),
        ("file", "index_owed", False),
        ("file", "index_renew", False),
        ("sqlite", "index_renew", False),
        ("file", "maintenance_busy", False),
        ("sqlite", "maintenance_busy", True),
        ("file", "maintenance_stop", False),
        ("sqlite", "maintenance_stop", False),
        ("file", "registry_busy", False),
        ("sqlite", "registry_busy", True),
        ("file", "registry_stop", False),
        ("sqlite", "registry_stop", False),
        ("file", "combined", False),
        ("sqlite", "combined", True),
        ("file", "after_claim", True),
        ("sqlite", "after_claim", False),
        ("file", "after_claim_off", False),
        ("sqlite", "after_claim_off", True),
        ("file", "interrupted", True),
        ("sqlite", "interrupted", False),
    ],
)
def test_ready_native_guard_publishes_a_runnable_settlement_plan(tmp_path, monkeypatch, provider, case, complete):
    from loopx.control_plane.turn_driver.decision_capture import read_context_read_reference

    project, runtime, registry = _write_fixture(tmp_path)
    _initialize_fixture_authority(project, runtime, provider=provider, handoff_mode="hard_lease")
    off = case == "after_claim_off"
    guard, original = _ready_settlement_guard(tmp_path, monkeypatch, project, runtime, registry,
        "off" if off else "on", claim_after_guard=case.startswith("after_claim"), complete=complete)
    cli = original["interaction_contract"]["cli_channel"]
    plan = cli["settlement_plan"]
    identity = original["heartbeat_receipt"]["settlement_identity"]
    assert plan["identity"] == identity
    assert cli["execution_preparation"]["state"] == "ready"
    validate, writeback, spend, terminal = plan["ordered_steps"]
    assert validate["command_condition"] == "todo_deliverable_complete"
    assert terminal["conditional"] is True and terminal["owner"] == "agent"
    assert plan["schema_version"] == "quota_settlement_plan_v2"
    assert "--settle-turn --settlement-receipt" in writeback["semantic_closeout_command_template"]
    assert spend["owner"] == "runtime" and "command_template" not in spend
    assert cli["next_cli_actions"] == [writeback["command_template"]]
    if not off:
        _, recovery = read_context_read_reference(guard["recovery"]["reference_file"])
        projected = json.loads(Path(recovery["path"]).read_bytes())
        assert projected["interaction_contract"]["cli_channel"]["settlement_plan"] == plan
    if case in {"combined", "after_claim"}:
        from tests.control_plane.codex_checkpoint_fixture import selected_context_values

        command, pages = guard["first_read_command"], []
        while command:
            words = shlex.split(command)
            rc, page = _run_cli(registry, runtime, *words[words.index("quota"):], cwd=project)
            assert rc == 0 and page["ok"] and page["offset"] == sum(len(body.encode()) for body in pages)
            pages.append(page["content"])
            command = page.get("next_command")
        values = selected_context_values("".join(pages))
        cli_path = "/interaction_contract/cli_channel"
        assert cli_path + "/next_cli_actions" not in values
        assert values[cli_path + "/settlement_plan/ordered_steps/1/command_template"] == writeback["command_template"]

    vision = tmp_path / "vision.json"
    vision.write_text(json.dumps({
        "schema_version": "goal_vision_replan_contract_v0", "state": "vision_patch_proposed",
        "vision_patch": {"acceptance_summary": "Verified an intermediate result. The original work remains open."},
        "path_delta": {"outcome": "continue", "prior_assumption": "The scoped result needed verification.",
                       "observed_reality": "The independently checked result advances the current route.",
                       "retained": ["Original requirements"], "evidence_refs": ["evidence:validation"]},
    }))
    command = writeback["semantic_closeout_command_template"]
    for key, value in {"<validated_progress>": "verified_slice", "<scale>": "implementation",
                       "<outcome>": "outcome_progress", "<file>": shlex.quote(str(vision))}.items():
        command = command.replace(key, value)
    command += " --no-global-sync --suppress-external-sinks"
    if case.startswith("index_"):
        if case in {"index_committed", "index_owed"}:
            first = command if case == "index_committed" else command.replace("--settle-turn --settlement-receipt", "")
            rc, written = _run_generated_cli(first, registry_path=registry, cwd=project)
            assert rc == 0 and written["appended"], written
            assert _spend_run_count(runtime) == int(case == "index_committed")
        if case in {"index_release", "index_committed", "index_owed", "index_renew"}:
            action = "renew" if case == "index_renew" else "release"
            proof = cli["execution_preparation"]["lease_proof"]
            rc, changed = _run_cli(
                registry, runtime, "task-lease", action, "--goal-id", GOAL_ID, "--todo-id", TODO_ID,
                "--owner", AGENT_ID, "--idempotency-key", proof["idempotency_key"],
                "--expected-version", str(proof["expected_version"]), cwd=project,
            )
            assert rc == 0 and changed["renewed" if action == "renew" else "released"], changed

        index = runtime / "goals" / GOAL_ID / "runs" / "index.jsonl"
        # Keep the real fences through two slow intervals. A late stop must still win.
        with _lock_peer(index, run_index=True) as peer, monkeypatch.context() as patch:
            def release(elapsed):
                if elapsed == 12:
                    if case == "index_stop":
                        data = json.loads(registry.read_text())
                        data["goals"][0]["activation"] = {"state": "stopped"}
                        registry.write_text(json.dumps(data))
                    assert peer.stdin
                    peer.stdin.close()
                    assert peer.wait(timeout=10) == 0

            clock = _advance_lock_clock(patch, limit=29, on_poll=release)
            rc, result = _run_generated_cli(command, registry_path=registry, cwd=project)
            if case == "index_release":
                assert rc and result["error_code"] == "refresh_task_lease_unavailable", result
                assert not result["appended"] and _spend_run_count(runtime) == 0
                assert clock.monotonic() < 12 and peer.poll() is None
                return
        assert clock.monotonic() >= 12
        if case in {"index_committed", "index_owed"}:
            assert result["idempotent_replay"]
        if case == "index_stop":
            assert rc != 0 and not result["appended"] and _spend_run_count(runtime) == 0
            assert "stopped" in result["error"].lower()
            return
    elif case in {"registry_busy", "registry_stop", "maintenance_busy", "maintenance_stop"}:
        from contextlib import ExitStack

        from loopx.control_plane.quota import execution_preparation as preparation
        from loopx.file_lock import exclusive_mutation_file_lock, exclusive_run_index_lock

        maintenance = preparation.shadow_maintenance_lock_target(runtime, GOAL_ID)
        if case.startswith("maintenance_"):
            name, target = "exclusive_mutation_file_lock", maintenance
        else:
            name, target = "exclusive_cross_runtime_file_lock", registry.resolve()
        acquire = getattr(preparation, name)
        attempts = []

        @contextmanager
        def compete(path, **kwargs):
            if path != target:
                with acquire(path, **kwargs) as lock:
                    yield lock
                return
            if kwargs.get("timeout_seconds") == 0:
                attempts.append(path)
                if len(attempts) == 1:
                    with acquire(path, operation="native_conversation_turn_launch"):
                        if case.endswith("_stop"):
                            data = json.loads(registry.read_text())
                            data["goals"][0]["activation"] = {"state": "stopped"}
                            registry.write_text(json.dumps(data))
                        with acquire(path, **kwargs):
                            pytest.fail("writeback entered a busy lock")
            else:
                # The outer wait must not block a peer that needs the index
                # and maintenance in the opposite order.
                with exclusive_mutation_file_lock(preparation.shadow_maintenance_lock_target(runtime, GOAL_ID),
                                                  timeout_seconds=0), exclusive_run_index_lock(
                    runtime / "goals" / GOAL_ID / "runs" / "index.jsonl", operation="peer",
                ):
                    attempts.append("released")
                # Keep a real competing writer through the generic five-second
                # mutation deadline. Advance only the lock poller's clock.
                with ExitStack() as writer, monkeypatch.context() as patch:
                    writer.enter_context(acquire(path, operation="native_conversation_turn_launch"))

                    def release(elapsed):
                        if elapsed == 8:
                            writer.close()

                    _advance_lock_clock(patch, limit=30, on_poll=release)
                    with acquire(path, **kwargs) as lock:
                        yield lock
                    return
            with acquire(path, **kwargs) as lock:
                yield lock

        with monkeypatch.context() as patch:
            patch.setattr(preparation, name, compete)
            rc, result = _run_generated_cli(command, registry_path=registry, cwd=project)
        if case.endswith("_stop"):
            assert rc != 0 and result["appended"] is False and _spend_run_count(runtime) == 0
            assert result["error_code"] == "goal_stopped"
            assert "stopped" in result["error"].lower(), result
            assert attempts[:2] == [target, "released"]
            return
        assert attempts == [target, "released", target]
    elif case == "interrupted":
        from contextlib import chdir, redirect_stdout
        from io import StringIO
        from types import SimpleNamespace
        from loopx.cli import main
        from loopx.cli_commands import refresh_settlement

        def fail_child(argv, **kwargs):
            assert "spend-slot" in argv and identity["turn_instance_id"] in argv
            raise OSError("fixture child unavailable before debit")

        stdout = StringIO()
        with monkeypatch.context() as fault, chdir(project), redirect_stdout(stdout):
            fault.setattr(refresh_settlement, "subprocess", SimpleNamespace(
                run=fail_child, TimeoutExpired=subprocess.TimeoutExpired))
            assert main(shlex.split(command)[1:]) != 0
        failed = json.loads(stdout.getvalue())
        assert failed["appended"] and failed["settlement_identity"] == identity, failed
        assert failed["settlement_progress"]["state"] == "spend_required" and _spend_run_count(runtime) == 0
        owed = failed["settlement_owed"]
        assert owed["effect_id"] == identity["effect_id"] and owed["kind"] == "quota_spend"
        rc, result = _run_generated_cli(owed["command"], registry_path=registry, cwd=project)
    else:
        rc, result = _run_generated_cli(
            command,
            registry_path=registry,
            cwd=project,
            via_subprocess=(case == "combined" and not complete),
        )
    assert rc == 0 and result["ok"] and result["settlement_identity"] == identity, result
    assert result["settlement_progress"]["state"] == "settled"
    assert result["settlement_identity"] == identity
    # Claim re-entry appends the readiness upgrade under the original Turn.
    expected_admission_events = 2 if case.startswith("after_claim") else 1
    assert _heartbeat_receipt_count(runtime, TURN_ID) == expected_admission_events
    assert _spend_run_count(runtime) == 1
    rc, replay = _run_generated_cli(command, registry_path=registry, cwd=project)
    assert rc == 0 and replay["settlement_progress"]["state"] == "settled", replay
    assert replay["idempotent_replay"] and _spend_run_count(runtime) == 1


def _remove_native_spend_markers(index: Path, *debits: dict) -> None:
    # A pre-transaction fixture must have neither commit metadata nor a
    # transaction at the original effect. Keep unrelated state untouched.
    markers = list((index.parent / ".transactions" / "quota-spend").glob("*.json"))
    assert len(markers) == len(debits)
    assert {json.loads(path.read_bytes())["effect_id"] for path in markers} == {
        row["effect_ref"] for row in debits
    }
    for path in markers:
        path.unlink()


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_debit_releases_peer_locks_before_waiting_and_rechecks_the_same_effect(tmp_path, monkeypatch, provider):
    from contextlib import ExitStack

    from loopx.control_plane.coordination.shadow_management import shadow_maintenance_lock_target
    from loopx.control_plane.goals.source_session_registry_state import guard_path
    from loopx.file_lock import exclusive_cross_runtime_file_lock

    project, runtime, registry = _write_fixture(tmp_path, provider=provider)
    binding = ["--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", TODO_ID, "--turn-instance-id", TURN_ID]
    rc, guard = _run_cli(registry, runtime, "quota", "should-run", "--codex-app", *binding, cwd=project)
    assert rc == 0, guard
    identity = guard["heartbeat_receipt"]["settlement_identity"]
    rc, receipt = _run_cli(registry, runtime, "refresh-state", *binding, "--classification", "verified",
        "--delivery-batch-scale", "implementation", "--delivery-outcome", "outcome_progress",
        "--delivery-boundary", "in_flight_continuation", "--no-global-sync", "--suppress-external-sinks", cwd=project)
    assert rc == 0 and receipt["settlement_progress"]["state"] == "spend_required"
    marker = guard_path(registry.resolve(), GOAL_ID)
    maintenance = shadow_maintenance_lock_target(runtime.resolve(), GOAL_ID)
    index = runtime / "goals" / GOAL_ID / "runs" / "index.jsonl"
    debit = ["quota", "spend-slot", *binding, "--execute", "--slots", "1", "--source", "heartbeat"]
    with _lock_peer(marker) as peer, ExitStack() as writer, monkeypatch.context() as patch:
        def release(poll):
            with exclusive_cross_runtime_file_lock(index, timeout_seconds=0):
                if poll == 1:
                    # The lifetime owner still needs maintenance to finish.
                    writer.enter_context(exclusive_cross_runtime_file_lock(maintenance, timeout_seconds=0))
                    peer.stdin.close()
                    assert peer.wait(timeout=10) == 0
                else:
                    # A maintenance miss must discard every previous witness.
                    with exclusive_cross_runtime_file_lock(marker, timeout_seconds=0), \
                            exclusive_cross_runtime_file_lock(registry.resolve(), timeout_seconds=0):
                        writer.close()

        clock = _advance_lock_clock(patch, limit=2, on_poll=release)
        rc, result = _run_cli(registry, runtime, *debit, cwd=project)
        assert rc == 0 and clock.monotonic() == 2, result
    rc, replay = _run_cli(registry, runtime, *debit, cwd=project)
    assert rc == 0 and replay["settlement_identity"] == identity
    assert _spend_run_count(runtime) == _heartbeat_receipt_count(runtime, TURN_ID) == 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_exact_spend_and_combined_replay_reject_disagreeing_billing_terms(tmp_path, provider):
    project, runtime, registry = _write_fixture(tmp_path)
    _initialize_fixture_authority(project, runtime, provider=provider)
    binding = ["--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
               "--todo-id", TODO_ID, "--turn-instance-id", TURN_ID]
    rc, guard = _run_cli(registry, runtime, "quota", "should-run", "--codex-app", *binding, cwd=project)
    assert rc == 0, guard
    original = guard["heartbeat_receipt"]["settlement_identity"]
    refresh = ["refresh-state", *binding, "--classification", "verified_billing_replay",
        "--delivery-batch-scale", "implementation", "--delivery-outcome", "outcome_progress",
        "--delivery-boundary", "in_flight_continuation", "--no-global-sync", "--suppress-external-sinks"]
    combined = [*refresh, "--settle-turn", "--settlement-receipt"]
    spend = ["quota", "spend-slot", *binding, "--execute"]
    debit = [*spend, "--slots", "1", "--source", "heartbeat"]
    rc, delivery = _run_cli(registry, runtime, *refresh, cwd=project)
    assert rc == 0 and delivery["settlement_progress"]["state"] == "spend_required", delivery
    for slots, source in (("2", "heartbeat"), ("1", "visible-goal")):
        rc, wrong = _run_cli(registry, runtime, *spend, "--slots", slots, "--source", source, cwd=project)
        assert rc != 0 and not wrong["ok"] and not wrong["appended"], wrong
        assert _spend_run_count(runtime) == 0

    rc, settled = _run_cli(registry, runtime, *combined, cwd=project)
    assert rc == 0 and settled["settlement_progress"]["state"] == "settled", settled
    assert settled["settlement_identity"]["effect_id"] == original["effect_id"]
    log = runtime / "goals" / GOAL_ID / "rollout-event-log.jsonl"
    index = log.parent / "runs" / "index.jsonl"
    receipt_log = log.read_text(encoding="utf-8")
    initial_index = index.read_bytes()
    debit_record, = (record for line in initial_index.splitlines()
                     if (record := json.loads(line))["classification"] == "quota_slot_spent")
    artifact = Path(debit_record["json_path"])
    assert artifact.resolve().is_relative_to(runtime.resolve())
    # A committed transaction must still have both artifacts on replay. An
    # intact index and a complete event cannot certify a damaged transaction.
    assert debit_record["quota_spend_commit"]

    def assert_damaged_debit_rejected():
        for command in (combined, debit):
            rc, rejected = _run_cli(registry, runtime, *command, cwd=project)
            assert rc != 0 and not rejected["ok"], rejected
            assert rejected.get("error_code") == "malformed_settlement_state", rejected
            assert rejected.get("settlement_progress", {}).get("state") != "settled"
            assert not rejected.get("settlement_owed") and not rejected.get("appended")
            assert log.read_text(encoding="utf-8") == receipt_log and index.read_bytes() == initial_index

    for path in (artifact, Path(debit_record["markdown_path"])):
        saved = path.rename(tmp_path / path.name)
        assert_damaged_debit_rejected()
        saved.rename(path)
        for command in (combined, debit):
            rc, replay = _run_cli(registry, runtime, *command, cwd=project)
            assert rc == 0 and replay["ok"] and replay["idempotent_replay"], replay
            assert replay["settlement_identity"] == original
            assert not replay.get("appended") and index.read_bytes() == initial_index
            assert log.read_text(encoding="utf-8") == receipt_log

    for field, bad_value in ((None, None), ("slots", 2), ("source", "visible-goal"),
                              ("missing", None), ("legacy_empty", ""), ("legacy_empty", None),
                              ("missing_artifact", None), ("missing", None), ("legacy_empty", None),
                              ("slots", 2), ("source", "visible-goal"),
                              ("unknown_admission_source", None), ("unknown_legacy_terms", None)):
        rows = [json.loads(line) for line in receipt_log.splitlines()]
        receipt, = (row for row in rows if row["event_kind"] == "quota_spend" and row["agent_id"] == AGENT_ID)
        details = receipt["details"]
        assert details["settlement_effect_id"] == original["effect_id"]
        assert details["slots"] == 1 and details["source"] == "heartbeat"
        if field == "missing":
            details.pop("slots")
            details.pop("source")
        elif field == "legacy_empty":
            details.update(slots=bad_value, source=bad_value)
        elif field == "missing_artifact":
            # Losing the index metadata alone cannot downgrade a native debit.
            rows_index = [json.loads(line) for line in initial_index.splitlines()]
            legacy, = (row for row in rows_index if row["classification"] == "quota_slot_spent")
            legacy.pop("quota_spend_commit")
            initial_index = "".join(json.dumps(row) + "\n" for row in rows_index).encode()
            index.write_bytes(initial_index)
            artifact.rename(tmp_path / "legacy-unavailable-spend.json")
            log.write_text(receipt_log, encoding="utf-8")
            assert_damaged_debit_rejected()
            _remove_native_spend_markers(index, legacy)
        elif field in ("unknown_admission_source", "unknown_legacy_terms"):
            admission, = (row for row in rows if row["event_kind"] == "quota_should_run")
            assert admission["details"].pop("quota_spend_source") == "heartbeat"
            if field == "unknown_legacy_terms":
                details.pop("slots")
                details.pop("source")
        elif field is not None:
            details[field] = bad_value
        log.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        before = log.read_bytes()
        missing_artifact = not artifact.exists()
        if field in ("slots", "source", "missing", None):
            rc, wake = _run_cli(registry, runtime, "quota", "should-run", *binding[:4],
                                "--dry-run", "--context-delivery", "off", cwd=project)
            if field in ("slots", "source"):
                assert rc != 0 and not wake["ok"] and not wake["should_run"], wake
                assert f"original Turn admission and quota spend receipt disagree on {field}" in wake["reason"]
                assert not wake.get("selected_todo") and not wake.get("execution_preparation")
                assert not wake.get("normal_delivery_allowed")
            elif missing_artifact:
                # A legacy receipt may omit terms, but an unreadable ledger
                # still prevents new work independently of receipt agreement.
                assert rc == 0 and wake["ok"] and wake["effective_action"] == "blocked_health", wake
                assert not wake["should_run"] and not wake["normal_delivery_allowed"]
            else:
                assert rc == 0 and wake["ok"] and wake["normal_delivery_allowed"], wake
            assert log.read_bytes() == before and index.read_bytes() == initial_index
        # A caller cannot make a conflicting source valid by supplying that
        # same source on replay once only the index and receipt remain.
        commands = (combined, debit) if missing_artifact else (debit, combined)
        if field == "source" and missing_artifact:
            commands += ((*spend, "--slots", "1", "--source", bad_value),)
        for command in commands:
            rc, replay = _run_cli(registry, runtime, *command, cwd=project)
            if field in ("slots", "source", "unknown_admission_source"):
                assert rc != 0 and not replay["ok"], replay
                basis = "original Turn admission" if missing_artifact else "recorded debit"
                diagnostic = replay.get("reason") or replay.get("error") or ""
                expected = ("original Turn admission has no verifiable billing source"
                            if field == "unknown_admission_source"
                            else f"{basis} and quota spend receipt disagree on {field}")
                assert expected in diagnostic, replay
                assert replay.get("settlement_progress", {}).get("state") != "settled", replay
                assert not replay.get("settlement_owed"), replay
            else:
                assert rc == 0 and replay["ok"] and replay["idempotent_replay"], replay
                assert replay["settlement_identity"]["effect_id"] == original["effect_id"]
            assert not replay.get("appended"), replay
            assert log.read_bytes() == before and index.read_bytes() == initial_index
            assert _heartbeat_receipt_count(runtime, TURN_ID) == 1 and _spend_run_count(runtime) == 1


@pytest.mark.parametrize(("provider", "repair_entry"), [
    pytest.param("sqlite", "spend", id="spend-sqlite"),
    pytest.param("file", "refresh", id="refresh-file"),
])
def test_missing_spend_receipt_preserves_the_original_debit(tmp_path, provider, repair_entry):
    project, runtime, registry = _write_fixture(tmp_path)
    _initialize_fixture_authority(project, runtime, provider=provider)
    binding = ["--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
               "--todo-id", TODO_ID, "--turn-instance-id", TURN_ID]
    rc, guard = _run_cli(registry, runtime, "quota", "should-run", "--codex-app", *binding, cwd=project)
    assert rc == 0, guard
    original = guard["heartbeat_receipt"]["settlement_identity"]
    combined = ["refresh-state", *binding, "--classification", "verified_billing_repair",
        "--delivery-batch-scale", "implementation", "--delivery-outcome", "outcome_progress",
        "--delivery-boundary", "in_flight_continuation", "--no-global-sync", "--suppress-external-sinks",
        "--settle-turn", "--settlement-receipt"]
    debit = ["quota", "spend-slot", *binding, "--slots", "1", "--source", "heartbeat", "--execute"]
    rc, settled = _run_cli(registry, runtime, *combined, cwd=project)
    assert rc == 0 and settled["settlement_progress"]["state"] == "settled", settled

    log = runtime / "goals" / GOAL_ID / "rollout-event-log.jsonl"
    index = log.parent / "runs" / "index.jsonl"
    original_index = index.read_bytes()
    debit_record, = (row for line in original_index.splitlines()
                     if (row := json.loads(line))["classification"] == "quota_slot_spent")
    artifact = Path(debit_record["json_path"])
    original_artifact = artifact.read_bytes()
    records = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    receipt, = (row for row in records if row["event_kind"] == "quota_spend")
    retained = [row for row in records if row is not receipt]
    log.write_text("".join(json.dumps(row) + "\n" for row in retained), encoding="utf-8")

    rc, repaired = _run_cli(registry, runtime, *(debit if repair_entry == "spend" else combined), cwd=project)
    assert rc == 0 and repaired["ok"], repaired
    assert repaired["settlement_progress"]["state"] == "settled", repaired
    assert repaired["settlement_identity"]["effect_id"] == original["effect_id"]
    assert not repaired.get("settlement_owed"), repaired
    recovered_log = log.read_bytes()
    after = [json.loads(line) for line in recovered_log.splitlines()]
    assert [row for row in after if row["event_kind"] != "quota_spend"] == retained
    recovered, = (row for row in after if row["event_kind"] == "quota_spend")
    assert recovered["details"]["settlement_effect_id"] == original["effect_id"]
    assert recovered["details"]["slots"] == receipt["details"]["slots"] == 1
    assert recovered["details"]["source"] == receipt["details"]["source"] == "heartbeat"
    for command in (debit, combined):
        rc, replay = _run_cli(registry, runtime, *command, cwd=project)
        assert rc == 0 and replay["ok"] and replay["idempotent_replay"], replay
        assert replay["settlement_identity"]["effect_id"] == original["effect_id"]
        assert not replay.get("appended") and not replay.get("settlement_owed"), replay
    assert log.read_bytes() == recovered_log
    assert index.read_bytes() == original_index and artifact.read_bytes() == original_artifact
    assert _heartbeat_receipt_count(runtime, TURN_ID) == 1 and _spend_run_count(runtime) == 1


@pytest.mark.parametrize(("provider", "artifact_format"), [
    pytest.param("sqlite", "current", id="current-sqlite"),
    pytest.param("file", "legacy", id="legacy-file"),
])
def test_exact_spend_and_refresh_reject_another_turns_debit_file(
    tmp_path, provider, artifact_format,
):
    project, runtime, registry = _write_fixture(tmp_path)
    _initialize_fixture_authority(project, runtime, provider=provider)
    commands, identities = {}, {}
    for turn in (TURN_ID, f"{TURN_ID}-second"):
        binding = ["--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
                   "--todo-id", TODO_ID, "--turn-instance-id", turn]
        rc, guard = _run_cli(registry, runtime, "quota", "should-run", "--codex-app", *binding, cwd=project)
        assert rc == 0 and guard["should_run"], guard
        identities[turn] = guard["heartbeat_receipt"]["settlement_identity"]
        combined = ["refresh-state", *binding, "--classification", "verified_debit_identity",
            "--delivery-batch-scale", "implementation", "--delivery-outcome", "outcome_progress",
            "--delivery-boundary", "in_flight_continuation", "--no-global-sync", "--suppress-external-sinks",
            "--settle-turn", "--settlement-receipt"]
        spend = ["quota", "spend-slot", *binding, "--slots", "1", "--source", "heartbeat", "--execute", "--verbose"]
        rc, settled = _run_cli(registry, runtime, *combined, cwd=project)
        assert rc == 0 and settled["settlement_progress"]["state"] == "settled", settled
        assert settled["settlement_identity"] == identities[turn]
        commands[turn] = (combined, spend)

    log = runtime / "goals" / GOAL_ID / "rollout-event-log.jsonl"
    index = log.parent / "runs" / "index.jsonl"
    rows = [json.loads(line) for line in index.read_bytes().splitlines()]
    target, sibling = (row for row in rows if row["classification"] == "quota_slot_spent")
    assert target["settlement_identity"] == identities[TURN_ID]
    assert sibling["settlement_identity"] == identities[f"{TURN_ID}-second"]
    artifacts = [Path(row["json_path"]) for row in (target, sibling)]
    if artifact_format == "legacy":
        # The historical Python writer retained Turn/effect bindings, but no
        # commit metadata. Equal timestamps must not authenticate another Turn.
        for row, path in zip((target, sibling), artifacts):
            record = json.loads(path.read_bytes())
            row.pop("quota_spend_commit")
            record.pop("quota_spend_commit")
            row["generated_at"] = record["generated_at"] = "2026-11-01T12:00:00Z"
            path.write_text(json.dumps(record) + "\n", encoding="utf-8")
        index.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        _remove_native_spend_markers(index, target, sibling)
    original_artifacts = [path.read_bytes() for path in artifacts]
    assert [(json.loads(data)["quota_event"]["slots"], json.loads(data)["quota_event"]["source"])
            for data in original_artifacts] == [(1, "heartbeat"), (1, "heartbeat")]
    original_index = index.read_bytes()
    original_log = log.read_bytes()
    target["json_path"] = sibling["json_path"]
    index.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    redirected_index = index.read_bytes()

    for receipt_kind in ("current", "legacy", "missing"):
        if receipt_kind != "current":
            retained = []
            for line in original_log.splitlines():
                row = json.loads(line)
                if row["event_kind"] == "quota_spend" and row["run_id"] == TURN_ID:
                    if receipt_kind == "missing":
                        continue
                    row["details"].pop("slots")
                    row["details"].pop("source")
                retained.append(row)
            log.write_text("".join(json.dumps(row) + "\n" for row in retained), encoding="utf-8")
        before = log.read_bytes()
        for command in commands[TURN_ID]:
            rc, rejected = _run_cli(registry, runtime, *command, cwd=project)
            assert rc != 0 and not rejected["ok"], rejected
            reason = (rejected.get("verbose_debug", {}).get("error")
                      or rejected.get("error") or rejected.get("reason") or "")
            assert "quota spend JSON artifact identity does not match its index row" in reason, rejected
            assert rejected.get("settlement_progress", {}).get("state") != "settled", rejected
            assert log.read_bytes() == before and index.read_bytes() == redirected_index
            assert _spend_run_count(runtime) == 2

    assert [path.read_bytes() for path in artifacts] == original_artifacts
    index.write_bytes(original_index)
    rc, recovered = _run_cli(registry, runtime, *commands[TURN_ID][0], cwd=project)
    assert rc == 0 and recovered["settlement_progress"]["state"] == "settled", recovered
    assert recovered["settlement_identity"] == identities[TURN_ID]
    assert _spend_run_count(runtime) == 2 and index.read_bytes() == original_index



@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_receipt_capture_failure_keeps_committed_receipts_and_exact_retry(tmp_path, provider):
    from loopx.control_plane.turn_driver import decision_capture

    if not decision_capture.private_capture_supported():
        # This case models a real capture-privacy failure by loosening POSIX
        # mode bits. Hosts without private capture support never reach that
        # branch: the composed settlement returns the evaluated result inline
        # with `quota_decision_capture_unsupported`, which
        # test_composed_settlement_keeps_commit_when_private_capture_is_unsupported
        # covers cross-platform.
        pytest.skip("chmod cannot revoke private capture on this host")
    project, runtime, registry = _write_fixture(tmp_path)
    _initialize_fixture_authority(project, runtime, provider=provider)
    binding = ["--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
               "--todo-id", TODO_ID, "--turn-instance-id", TURN_ID]
    rc, guard = _run_cli(registry, runtime, "quota", "should-run", "--codex-app", *binding, cwd=project)
    assert rc == 0, guard
    private = runtime / "context-delivery"
    private.mkdir(mode=0o700, exist_ok=True)
    private.chmod(0o755)
    command = ["refresh-state", *binding, "--classification", "verified_receipt_recovery",
        "--delivery-batch-scale", "implementation", "--delivery-outcome", "outcome_progress",
        "--delivery-boundary", "in_flight_continuation", "--no-global-sync", "--suppress-external-sinks",
        "--settle-turn", "--settlement-receipt"]
    rc, failed = _run_cli(registry, runtime, *command, cwd=project)
    assert rc != 0 and failed["ok"] is False
    assert failed["settlement_progress"]["state"] == "settled"
    assert len(failed["settlement_result"]["receipts"]) == 3
    assert _spend_run_count(runtime) == 1
    private.chmod(0o700)
    rc, replay = _run_cli(registry, runtime, *command, cwd=project)
    assert rc == 0, replay
    assert replay["settlement_identity"] == failed["settlement_identity"]
    assert len(replay["settlement_result"]["receipts"]) == 3
    assert _spend_run_count(runtime) == 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_composed_settlement_keeps_commit_when_private_capture_is_unsupported(
    tmp_path, monkeypatch, capsys, provider,
):
    from loopx.cli import main
    from loopx.control_plane.turn_driver import decision_capture

    project, runtime, registry = _write_fixture(tmp_path)
    _initialize_fixture_authority(project, runtime, provider=provider)
    binding = ["--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
               "--todo-id", TODO_ID, "--turn-instance-id", TURN_ID]
    rc, guard = _run_cli(registry, runtime, "quota", "should-run", "--codex-app", *binding, cwd=project)
    assert rc == 0, guard
    identity = guard["heartbeat_receipt"]["settlement_identity"]
    command = ["refresh-state", *binding, "--classification", "verified_capture_boundary",
        "--delivery-batch-scale", "implementation", "--delivery-outcome", "outcome_progress",
        "--delivery-boundary", "in_flight_continuation", "--no-global-sync", "--suppress-external-sinks",
        "--settle-turn", "--settlement-receipt"]

    def run():
        with monkeypatch.context() as unsupported:
            unsupported.setattr(decision_capture, "private_capture_supported", lambda: False)
            unsupported.chdir(project)
            code = main(["--registry", str(registry), "--runtime-root", str(runtime),
                "--format", "json", *command])
            return code, json.loads(capsys.readouterr().out)

    code, settled = run()
    # The plan-composed command carries no output option the caller can remove,
    # so a host without private capture must not turn commitment into refusal.
    assert code == 0 and settled["ok"] is True, settled
    assert settled["settlement_progress"]["state"] == "settled"
    assert settled["settlement_identity"] == identity
    assert len(settled["settlement_result"]["receipts"]) == 3
    delivery = settled["result_delivery_error"]
    assert delivery["error_code"] == "quota_decision_capture_unsupported"
    assert "--max-page-output-bytes" not in json.dumps(delivery)
    assert "result_details" not in settled
    assert _spend_run_count(runtime) == 1
    assert not (runtime / "context-delivery").exists()

    code, replay = run()
    assert code == 0 and replay["ok"] is True, replay
    assert replay["settlement_identity"] == identity
    assert replay["result_delivery_error"]["error_code"] == "quota_decision_capture_unsupported"
    assert _spend_run_count(runtime) == 1

    if not decision_capture.private_capture_supported():
        # This host cannot establish private capture privacy at all, so there is
        # no bounded receipt to compare against. The unsupported-path assertions
        # above are the cross-platform contract; only POSIX continues below.
        return

    # POSIX keeps the bounded receipt it already had on the same Turn.
    private = runtime / "context-delivery"
    private.mkdir(mode=0o700, exist_ok=True)
    private.chmod(0o700)
    with monkeypatch.context() as capture:
        capture.chdir(project)
        assert main(["--registry", str(registry), "--runtime-root", str(runtime),
            "--format", "json", *command]) == 0
        bounded = json.loads(capsys.readouterr().out)
    assert "result_delivery_error" not in bounded
    assert bounded["settlement_identity"] == identity
    assert _spend_run_count(runtime) == 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_complete_turn_composition_failure_preserves_original_guard_and_recovers(tmp_path, monkeypatch, capsys, provider):
    import hashlib
    from loopx.cli import main
    from loopx.control_plane.effect_runtime import EffectRuntimeStartupError
    from loopx.control_plane.quota import turn_envelope

    project, runtime, registry = _write_fixture(tmp_path)
    _initialize_fixture_authority(project, runtime, provider=provider, handoff_mode="hard_lease")
    binding = ["--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", TODO_ID]
    assert _run_cli(registry, runtime, "todo", "claim", *binding, "--claimed-by", AGENT_ID, cwd=project)[0] == 0
    command = ["quota", "should-run", *binding, "--turn-instance-id", TURN_ID,
        "--runtime-profile", "generic_cli", "--context-delivery", "off"]
    directory = tmp_path / "failed-capture"
    def unavailable(*args, **kwargs):
        raise EffectRuntimeStartupError("synthetic complete-context transport unavailable", diagnostic_code="fixture_unavailable")
    with monkeypatch.context() as fault:
        fault.chdir(project)
        fault.setattr(turn_envelope, "compose_turn_decision", unavailable)
        assert main(["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
            *command, "--decision-output-dir", str(directory)]) == 1
        failed = json.loads(capsys.readouterr().out)
    saved = directory / "decision.json"
    original = saved.read_bytes()
    original_packet = json.loads(original)
    assert original_packet.get("schema_version") is None
    assert failed["heartbeat_receipt"]["settlement_identity"] == original_packet["heartbeat_receipt"]["settlement_identity"]
    assert _heartbeat_receipt_count(runtime, TURN_ID) == 1 and _spend_run_count(runtime) == 0
    page_bytes = min(8000, len(original) // 2)
    recovered_bytes, page_count = b"", 0
    while True:
        rc, page = _run_cli(registry, runtime, "quota", "context-read", "--capture-file", str(saved),
            "--capture-sha256", hashlib.sha256(original).hexdigest(), "--page-bytes", str(page_bytes),
            "--max-page-output-bytes", "12000", "--offset", str(len(recovered_bytes)), cwd=project)
        assert rc == 0 and page["ok"], page
        assert page["offset"] == len(recovered_bytes)
        recovered_bytes += page["content"].encode()
        page_count += 1
        if page["eof"]:
            break
    assert page_count > 1 and recovered_bytes == original
    rc, recovered = _run_cli(registry, runtime, *command, "--decision-output-dir", str(tmp_path / "recovered"), cwd=project)
    assert rc == 0 and recovered["schema_version"] == "loopx_turn_envelope_v1", recovered
    assert recovered["heartbeat_receipt"]["settlement_identity"] == failed["heartbeat_receipt"]["settlement_identity"]
    assert saved.read_bytes() == original
    assert _heartbeat_receipt_count(runtime, TURN_ID) == 1 and _spend_run_count(runtime) == 0


@pytest.mark.parametrize("flag", ["--turn-envelope", "--complete-turn"])
def test_retired_display_aliases_rejected_before_admission(tmp_path, flag, capsys):
    from loopx.cli import build_parser

    registry, runtime = tmp_path / "absent.json", tmp_path / "absent-runtime"
    with pytest.raises(SystemExit, match="2"):
        build_parser().parse_args([
            "--registry", str(registry), "--runtime-root", str(runtime), "quota", "should-run", flag,
        ])
    assert f"unrecognized arguments: {flag}" in capsys.readouterr().err
    assert not registry.exists() and not runtime.exists()


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_complete_turn_soft_claim_reuses_the_original_default_receipt(tmp_path, provider):
    project, runtime, registry = _write_fixture(tmp_path)
    _initialize_fixture_authority(project, runtime, provider=provider, handoff_mode="soft_claim")
    command = ["quota", "should-run", "--runtime-profile", "generic_cli", "--context-delivery", "off",
        "--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", TODO_ID, "--turn-instance-id", TURN_ID]
    rc, original = _run_cli(registry, runtime, *command, cwd=project)
    assert rc == 0 and original.get("schema_version") == "loopx_turn_envelope_v1"
    original_cli = original["interaction_contract"]["cli_channel"]
    assert original_cli["settlement_plan"]["schema_version"] == "quota_settlement_plan_v2"
    rc, complete = _run_cli(registry, runtime, *command, cwd=project)
    assert rc == 0 and complete["schema_version"] == "loopx_turn_envelope_v1", complete
    cli = complete["interaction_contract"]["cli_channel"]
    assert "execution_preparation" not in cli  # A soft claim never becomes a fabricated ready lease.
    assert cli["settlement_plan"]["schema_version"] == "quota_settlement_plan_v2"
    assert cli["settlement_plan"]["identity"] == original["heartbeat_receipt"]["settlement_identity"]
    assert complete["goal_boundary"] == original["goal_boundary"]
    assert complete["normal_delivery_allowed"] == original["normal_delivery_allowed"]
    assert len(cli["next_cli_actions"]) == 1
    assert _heartbeat_receipt_count(runtime, TURN_ID) == 1 and _spend_run_count(runtime) == 0
    assert original_cli["settlement_plan"]["schema_version"] == "quota_settlement_plan_v2"


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_stopped_goal_refuses_first_soft_claim_write_even_on_retry(tmp_path, provider):
    project, runtime, registry = _write_fixture(tmp_path)
    _initialize_fixture_authority(project, runtime, provider=provider, handoff_mode="soft_claim")
    binding = ["--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", TODO_ID, "--turn-instance-id", TURN_ID]
    rc, decision = _run_cli(registry, runtime, "quota", "should-run", "--codex-app", *binding, cwd=project)
    assert rc == 0 and decision["normal_delivery_allowed"]
    data = json.loads(registry.read_text())
    data["goals"][0]["activation"] = {"state": "stopped"}
    registry.write_text(json.dumps(data))
    for _ in range(2):
        rc, result = _run_cli(
            registry, runtime, "refresh-state", *binding, "--classification", "verified_delivery",
            "--delivery-batch-scale", "implementation", "--delivery-outcome", "outcome_progress",
            "--delivery-boundary", "in_flight_continuation", "--settle-turn", "--settlement-receipt",
            "--no-global-sync", "--suppress-external-sinks", cwd=project,
        )
        assert rc != 0 and not result["appended"] and "stopped" in result["error"].lower()
        assert result["error_code"] == "goal_stopped"
        assert _spend_run_count(runtime) == 0


def _read_selected_result(command):
    bodies = []
    while command:
        result = subprocess.run(shlex.split(command), capture_output=True, text=True, check=False)
        page = json.loads(result.stdout)
        assert result.returncode == 0 and len(result.stdout.encode()) <= 64000, page
        bodies.append(page["content"])
        command = page.get("next_command")
    return {row["pointer"]: row["value"] for row in json.loads("".join(bodies))["selections"]}


def test_receipt_keeps_unknown_controls_and_never_hides_partial_failure(tmp_path):
    from loopx.cli_commands.refresh_settlement import present_settled_refresh

    payload = {"ok": True, "settlement_progress": {"state": "settled"},
        "state": {"large_supporting_snapshot": "x" * 3000},
        "future_control": {"required_resolution": "preserve exactly"},
        "projection_outbox": {"status": "pending", "next_action": "retry"}}
    receipt = present_settled_refresh(payload, runtime_root=tmp_path)
    assert receipt["future_control"] == payload["future_control"]
    assert receipt["projection_outbox"] == payload["projection_outbox"]
    for update in ({"ok": False}, {"dry_run": True}, {"settlement_owed": {"command": "original"}},
                   {"settlement_progress": {"state": "spend_required"}}):
        original = {**payload, **update}
        assert present_settled_refresh(original, runtime_root=tmp_path) is original
    large = {**payload, "future_control": {"required_resolution": "x" * 100000}}
    bounded = present_settled_refresh(large, runtime_root=tmp_path)
    assert "Read the complete selected result controls before acting" in bounded["instruction"]
    assert "Supporting snapshots" in bounded["instruction"]
    selected = _read_selected_result(bounded["command"])
    assert selected["/future_control"] == large["future_control"]


def test_wide_failed_spend_keeps_nested_reader_and_parent_controls(tmp_path):
    from loopx.cli_commands.quota_capture import budgeted_settlement_result
    from loopx.cli_commands.refresh_settlement import present_settled_refresh

    child = {"ok": False, "appended": False, "future_recovery_control": {"detail": "step " * 15000}}
    child_view = budgeted_settlement_result(child, runtime_root=tmp_path, output_bytes=64000,
        reader_argv=[sys.executable, "-m", "loopx.entrypoint"])
    parent = {"ok": False, "error": "Original refusal", "quota_spend": child_view,
        "settlement_identity": {"effect_id": "original-effect"},
        "settlement_owed": {"command": "original owed command"},
        "another_control": "detail " * 10000}
    bounded = present_settled_refresh(parent, runtime_root=tmp_path)
    assert bounded["ok"] is False and "Read the complete selected result controls" in bounded["instruction"]
    selected = _read_selected_result(bounded["command"])
    assert selected["/settlement_identity"] == parent["settlement_identity"]
    assert selected["/settlement_owed"] == parent["settlement_owed"]
    assert selected["/quota_spend"] == child_view
    child_controls = _read_selected_result(selected["/quota_spend"]["command"])
    assert child_controls["/future_recovery_control"] == child["future_recovery_control"]

    (tmp_path / "context-delivery").chmod(0o755)
    fallback = present_settled_refresh(parent, runtime_root=tmp_path)
    assert fallback.pop("result_delivery_error")["error_code"] == "quota_decision_transport_failed"
    assert fallback == parent


def _repository_delivery(tmp_path, provider, *, handoff_mode="soft_claim"):
    project, runtime, registry = _write_fixture(tmp_path)
    state = project / f".codex/goals/{GOAL_ID}/ACTIVE_GOAL_STATE.md"
    state.write_text(state.read_text().replace(
        "action_kind=validate", "action_kind=validate task_repository=git:github.com/example/delivery"))
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    subprocess.run(["git", "-C", str(project), "remote", "add", "origin",
                    "https://github.com/example/delivery.git"], check=True)
    subprocess.run(["git", "-C", str(project), "-c", "user.name=Fixture", "-c",
                    "user.email=fixture@example.test", "commit", "--allow-empty", "-qm", "fixture"], check=True)
    delivery = tmp_path / "producing workspace"
    subprocess.run(["git", "-C", str(project), "worktree", "add", "--detach", str(delivery)],
                   check=True, capture_output=True)
    # The delivered project may itself contain a different LoopX implementation.
    # Changing the accounting cwd must not execute that implementation.
    trap = delivery / "loopx"
    trap.mkdir()
    (trap / "__init__.py").write_text("raise RuntimeError('wrong implementation selected')\n")
    _initialize_fixture_authority(project, runtime, provider=provider, handoff_mode=handoff_mode)
    return project, runtime, registry, delivery


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_combined_settlement_uses_producing_worktree_and_originating_cli(
    tmp_path, provider,
):
    project, runtime, registry, _delivery = _repository_delivery(tmp_path, provider)
    binding = ["--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
               "--todo-id", TODO_ID, "--turn-instance-id", TURN_ID]
    rc, guard = _run_cli(registry, runtime, "quota", "should-run", "--codex-app", *binding, cwd=project, via_subprocess=True)
    assert rc == 0, guard
    identity = guard["interaction_contract"]["cli_channel"]["settlement_plan"]["identity"]
    refresh = ["refresh-state", *binding, "--classification", "verified_worktree",
               "--delivery-batch-scale", "implementation", "--delivery-outcome", "outcome_progress",
               "--delivery-boundary", "in_flight_continuation", "--no-global-sync", "--suppress-external-sinks",
               "--delivery-workspace-path", "../producing workspace", "--settle-turn"]
    for replay in (False, True):
        rc, result = _run_cli(registry, runtime, *refresh, cwd=project, via_subprocess=True)
        assert rc == 0, result
        assert result["settlement_progress"]["state"] == "settled"
        assert result["settlement_identity"] == identity
        assert result["delivery_workspace"]["workspace_kind"] == "independent_git_worktree"
        assert _spend_run_count(runtime) == 1
        assert result.get("idempotent_replay", False) is replay


def _foreign_git_repository(root: Path) -> tuple[Path, Path]:
    repo = root / "foreign repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "remote", "add", "origin",
                    "https://github.com/example/other.git"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=Fixture", "-c",
                    "user.email=fixture@example.test", "commit", "--allow-empty", "-qm", "foreign"], check=True)
    worktree = root / "foreign worktree"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "--detach", str(worktree)],
                   check=True, capture_output=True)
    return repo, worktree


@pytest.mark.parametrize(
    ("provider", "registry_mode"),
    [
        ("file", "default"),
        ("sqlite", "default"),
        ("file", "relative"),
        ("sqlite", "absolute"),
    ],
)
def test_rejected_writeback_preserves_the_explicit_workspace_for_reentry(
    tmp_path, monkeypatch, provider, registry_mode,
):
    from contextlib import chdir, redirect_stdout
    from io import StringIO
    from tests.control_plane.codex_checkpoint_fixture import read_cli_policy_payload

    from loopx.cli_commands import project_lifecycle_refresh_state as refresh_command
    from loopx.entrypoint import main
    from loopx.file_lock import LockAcquireTimeoutError
    from loopx.state_refresh import render_state_refresh_markdown

    monkeypatch.delenv("LOOPX_REGISTRY", raising=False)
    project, runtime, registry, delivery = _repository_delivery(tmp_path, provider)
    config = json.loads(registry.read_text())
    config["goals"][0]["coordination"]["registered_agents"].append("fixture-peer")
    config["goals"][0]["workspace_guard_policy"] = {"peer_independent_worktree_required": True}
    registry.write_text(json.dumps(config))
    scope = ["--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", TODO_ID]
    turn = ["--turn-instance-id", TURN_ID]

    def invoke(cwd, arguments):
        stdout = StringIO()
        with chdir(cwd), redirect_stdout(stdout):
            code = main(arguments)
        return code, read_cli_policy_payload(stdout.getvalue(), returncode=code)

    admit_route = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json"]
    if registry_mode == "default":
        refresh_route = ["--runtime-root", str(runtime), "--format", "json"]
    elif registry_mode == "relative":
        refresh_route = ["--registry", "./.loopx/registry.json", "--runtime-root", str(runtime), "--format", "json"]
    else:
        refresh_route = admit_route

    code, admitted = invoke(delivery, [*admit_route, "quota", "should-run", "--codex-app",
                                       "--context-delivery", "off", *scope, *turn])
    assert code == 0 and admitted["normal_delivery_allowed"], admitted
    identity = admitted["heartbeat_receipt"]["settlement_identity"]
    refresh = ["refresh-state", *scope, "--classification", "verified_worktree",
               "--delivery-batch-scale", "implementation", "--delivery-outcome", "outcome_progress",
               "--delivery-boundary", "in_flight_continuation", "--no-global-sync", "--suppress-external-sinks",
               "--delivery-workspace-path", "../producing workspace", "--settle-turn"]

    def unavailable_lock(**_):
        raise LockAcquireTimeoutError(
            incident={"operator_action": "retry the original writeback"},
            incident_recorded=False, incident_channel="fixture",
        )

    with monkeypatch.context() as fault:
        fault.setattr(refresh_command, "refresh_state_run", unavailable_lock)
        code, refused = invoke(project, [*refresh_route, *refresh, *turn])
        missing_workspace = refresh.copy()
        missing_workspace[missing_workspace.index("--delivery-workspace-path") + 1] = "unavailable"
        missing_code, missing = invoke(project, [*refresh_route, *missing_workspace, *turn])
    assert code == 1 and refused["appended"] is False, refused
    assert refused["error_code"] == "lock_acquire_timeout", refused
    recovery = refused["settlement_recovery"]
    assert missing_code == 1 and missing["appended"] is False, missing
    assert "delivery_workspace_path" not in missing["settlement_recovery"]
    assert missing["settlement_recovery"]["next_cli_actions"] == recovery["next_cli_actions"]
    assert recovery["settlement_identity"] == identity
    command = shlex.split(recovery["next_cli_actions"][0])
    emitted_registry = Path(command[command.index("--registry") + 1])
    assert emitted_registry.is_absolute() and emitted_registry.samefile(registry), command
    code, wrong_workspace = invoke(project, command[1:])
    assert code == 0 and wrong_workspace["effective_action"] == "agent_workspace_repair", wrong_workspace
    assert _spend_run_count(runtime) == 0

    working_directory = Path(recovery["recovery_guard_workspace_path"])
    assert working_directory.is_absolute() and working_directory.samefile(delivery)
    assert Path(recovery["delivery_workspace_path"]).samefile(working_directory)
    assert str(working_directory) in render_state_refresh_markdown(refused)
    code, reentered = invoke(working_directory, command[1:])
    assert code == 0 and reentered["normal_delivery_allowed"], reentered
    assert reentered["heartbeat_receipt"]["settlement_identity"] == identity
    assert _spend_run_count(runtime) == 0
    for replay in (False, True):
        code, settled = invoke(project, [*refresh_route, *refresh, *turn])
        assert code == 0 and settled["settlement_progress"]["state"] == "settled", settled
        assert settled["settlement_identity"] == identity
        assert _spend_run_count(runtime) == 1
        assert settled.get("idempotent_replay", False) is replay


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_rejected_writeback_reenters_original_lease_worktree(tmp_path, monkeypatch, provider):
    from loopx.control_plane.coordination.shadow_management import shadow_maintenance_lock_target
    from loopx.control_plane.effect_runtime import CANONICAL_AUTHORITY_WRITE_TIMEOUT_SECONDS
    from loopx.state_refresh import render_state_refresh_markdown

    monkeypatch.setenv("LOOPX_TEST_FORCE_SUBPROCESS_CLI", "1")
    monkeypatch.setenv("PYTHONSAFEPATH", "1")
    project, runtime, registry, delivery = _repository_delivery(tmp_path, provider, handoff_mode="hard_lease")
    lease_workspace = tmp_path / "leased workspace"
    subprocess.run(["git", "-C", str(project), "worktree", "add", "--detach", str(lease_workspace)],
                   check=True, capture_output=True)
    todo_scope = ["--goal-id", GOAL_ID, "--todo-id", TODO_ID]
    scope = [*todo_scope, "--agent-id", AGENT_ID, "--turn-instance-id", TURN_ID]
    code, claim = _run_cli(
        registry, runtime, "task-lease", "acquire", *todo_scope, "--owner", AGENT_ID,
        "--idempotency-key", "fixture-lease", "--expected-version", "0",
        "--write-scope", "loopx/**", "--write-worktree", str(lease_workspace), cwd=lease_workspace,
    )
    assert code == 0 and claim["ok"], claim

    code, admitted = _run_cli(registry, runtime, "quota", "should-run", "--codex-app", *scope, cwd=lease_workspace)
    assert code == 0 and admitted["normal_delivery_allowed"], admitted
    identity = admitted["heartbeat_receipt"]["settlement_identity"]
    plan = admitted["interaction_contract"]["cli_channel"]["settlement_plan"]
    writeback = next(step for step in plan["ordered_steps"] if step["kind"] == "durable_writeback")
    closeout = (
        writeback["command_template"].replace("<validated_progress>", "verified_worktree")
        .replace("<scale>", "implementation").replace("<outcome>", "outcome_progress")
    )
    closeout += " " + shlex.join([
        "--format", "json", "--delivery-boundary", "in_flight_continuation", "--no-global-sync",
        "--suppress-external-sinks", "--delivery-workspace-path", str(delivery),
    ])
    # The peer owns the real lock. Advance only the lock poller's clock
    # for the two refusals, then recover and replay in fresh processes.
    target = shadow_maintenance_lock_target(runtime, GOAL_ID)
    with _lock_peer(target) as peer, monkeypatch.context() as patch:
        clock = _advance_lock_clock(patch, limit=2 * CANONICAL_AUTHORITY_WRITE_TIMEOUT_SECONDS)

        def blocked(workspace):
            start = clock.monotonic()
            code, result = _run_generated_cli(closeout, registry_path=registry, cwd=workspace)
            assert code == 1 and result["error_code"] == "lock_acquire_timeout", result
            assert result["appended"] is False and peer.poll() is None
            assert clock.monotonic() - start == CANONICAL_AUTHORITY_WRITE_TIMEOUT_SECONDS
            return result

        unavailable = blocked(delivery)
        refused = blocked(lease_workspace)
    assert peer.returncode == 0
    recovery = refused["settlement_recovery"]
    assert recovery["settlement_identity"] == identity
    assert Path(recovery["delivery_workspace_path"]).samefile(delivery)
    assert Path(recovery["recovery_guard_workspace_path"]).samefile(lease_workspace)
    assert "recovery_guard_workspace_path" not in unavailable["settlement_recovery"]
    assert f"Run the recovery guard from `{lease_workspace}`" in render_state_refresh_markdown(refused)
    assert f"Run the recovery guard from `{delivery}`" not in render_state_refresh_markdown(refused)
    assert _spend_run_count(runtime) == 0

    command = recovery["next_cli_actions"][0]
    code, wrong_guard = _run_generated_cli(command, registry_path=registry, cwd=delivery, via_subprocess=True)
    assert code == 0 and not wrong_guard["normal_delivery_allowed"], wrong_guard
    assert wrong_guard["interaction_contract"]["cli_channel"]["execution_preparation"]["reason_code"] == (
        "lease_workspace_divergence"
    )
    code, guard = _run_generated_cli(command, registry_path=registry,
                                    cwd=Path(recovery["recovery_guard_workspace_path"]), via_subprocess=True)
    assert code == 0 and guard["normal_delivery_allowed"], guard
    assert guard["heartbeat_receipt"]["settlement_identity"] == identity
    assert _spend_run_count(runtime) == 0

    for replay in (False, True):
        code, settled = _run_generated_cli(closeout, registry_path=registry, cwd=lease_workspace, via_subprocess=True)
        assert code == 0 and settled["settlement_progress"]["state"] == "settled", settled
        assert settled["settlement_identity"] == identity
        assert _spend_run_count(runtime) == 1 and settled.get("idempotent_replay", False) is replay


@pytest.mark.parametrize(("provider", "multi_agent"), [("file", True), ("sqlite", False)])
def test_rejected_writeback_omits_ineligible_delivery_workspaces(
    tmp_path, monkeypatch, provider, multi_agent,
):
    from contextlib import chdir, redirect_stdout
    from io import StringIO
    from tests.control_plane.codex_checkpoint_fixture import read_cli_policy_payload

    from loopx.cli_commands import project_lifecycle_refresh_state as refresh_command
    from loopx.entrypoint import main
    from loopx.file_lock import LockAcquireTimeoutError
    from loopx.state_refresh import render_state_refresh_markdown

    project, runtime, registry, delivery = _repository_delivery(tmp_path, provider)
    if multi_agent:
        config = json.loads(registry.read_text())
        config["goals"][0]["coordination"]["registered_agents"].append("fixture-peer")
        config["goals"][0]["workspace_guard_policy"] = {"peer_independent_worktree_required": True}
        registry.write_text(json.dumps(config))
    non_git = tmp_path / "plain workspace"
    non_git.mkdir()
    foreign_repo, foreign_worktree = _foreign_git_repository(tmp_path)
    regular_file = tmp_path / "not-a-directory.txt"
    regular_file.write_text("fixture\n", encoding="utf-8")

    scope = ["--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", TODO_ID]
    turn = ["--turn-instance-id", TURN_ID]
    route = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json"]

    def invoke(cwd, arguments):
        stdout = StringIO()
        with chdir(cwd), redirect_stdout(stdout):
            code = main(arguments)
        return code, read_cli_policy_payload(stdout.getvalue(), returncode=code)

    code, admitted = invoke(delivery, [*route, "quota", "should-run", "--codex-app",
                                       "--context-delivery", "off", *scope, *turn])
    assert code == 0 and admitted["normal_delivery_allowed"], admitted
    identity = admitted["heartbeat_receipt"]["settlement_identity"]

    def refresh_for(workspace_arg: str) -> list[str]:
        return [
            "refresh-state", *scope, "--classification", "verified_worktree",
            "--delivery-batch-scale", "implementation", "--delivery-outcome", "outcome_progress",
            "--delivery-boundary", "in_flight_continuation", "--no-global-sync", "--suppress-external-sinks",
            "--delivery-workspace-path", workspace_arg, "--settle-turn", *turn,
        ]

    illegal_directories = [str(non_git), str(foreign_repo), str(foreign_worktree)]
    if multi_agent:
        illegal_directories.insert(0, str(project))

    # Real writeback validation rejections must never echo an illegal directory.
    for illegal in illegal_directories:
        code, rejected = invoke(project, [*route, *refresh_for(illegal)])
        assert code == 1 and rejected["appended"] is False, (illegal, rejected)
        recovery = rejected["settlement_recovery"]
        assert recovery["settlement_identity"] == identity
        assert "delivery_workspace_path" not in recovery, (illegal, recovery)
        assert "Run the recovery guard from" not in render_state_refresh_markdown(rejected)
        assert _spend_run_count(runtime) == 0

    def unavailable_lock(**_):
        raise LockAcquireTimeoutError(
            incident={"operator_action": "retry the original writeback"},
            incident_recorded=False, incident_channel="fixture",
        )

    # Even when writeback fails before workspace validation (e.g. lock timeout),
    # illegal directories, files, and missing paths are omitted while the valid worktree is kept.
    with monkeypatch.context() as fault:
        fault.setattr(refresh_command, "refresh_state_run", unavailable_lock)
        code, valid = invoke(project, [*route, *refresh_for("../producing workspace")])
        assert code == 1 and valid["appended"] is False, valid
        valid_workspace = Path(valid["settlement_recovery"]["delivery_workspace_path"])
        assert valid_workspace.is_absolute() and valid_workspace.samefile(delivery)
        for bad_target in [*illegal_directories, str(regular_file), "unavailable"]:
            code, refused = invoke(project, [*route, *refresh_for(bad_target)])
            assert code == 1 and refused["appended"] is False, (bad_target, refused)
            recovery = refused["settlement_recovery"]
            assert recovery["settlement_identity"] == identity
            assert "delivery_workspace_path" not in recovery, (bad_target, recovery)
            assert recovery["next_cli_actions"] == valid["settlement_recovery"]["next_cli_actions"]
            assert "Run the recovery guard from" not in render_state_refresh_markdown(refused)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_rejected_writeback_rejects_foreign_repo_without_declared_task_repository(
    tmp_path, monkeypatch, provider,
):
    from contextlib import chdir, redirect_stdout
    from io import StringIO
    from tests.control_plane.codex_checkpoint_fixture import read_cli_policy_payload

    from loopx.cli_commands import project_lifecycle_refresh_state as refresh_command
    from loopx.entrypoint import main
    from loopx.file_lock import LockAcquireTimeoutError

    project, runtime, registry = _write_fixture(tmp_path)
    state = project / f".codex/goals/{GOAL_ID}/ACTIVE_GOAL_STATE.md"
    state.write_text(state.read_text().replace(
        "action_kind=validate", "action_kind=implement required_write_scopes=loopx/"))
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    subprocess.run(["git", "-C", str(project), "remote", "add", "origin",
                    "https://github.com/example/delivery.git"], check=True)
    subprocess.run(["git", "-C", str(project), "-c", "user.name=Fixture", "-c",
                    "user.email=fixture@example.test", "commit", "--allow-empty", "-qm", "fixture"], check=True)
    delivery = tmp_path / "producing workspace"
    subprocess.run(["git", "-C", str(project), "worktree", "add", "--detach", str(delivery)],
                   check=True, capture_output=True)
    _initialize_fixture_authority(project, runtime, provider=provider)
    config = json.loads(registry.read_text())
    config["goals"][0]["coordination"]["registered_agents"].append("fixture-peer")
    config["goals"][0]["coordination"]["write_scope"] = ["loopx/"]
    config["goals"][0]["workspace_guard_policy"] = {"peer_independent_worktree_required": True}
    registry.write_text(json.dumps(config))
    non_git = tmp_path / "plain workspace"
    non_git.mkdir()
    foreign_repo, foreign_worktree = _foreign_git_repository(tmp_path)

    scope = ["--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", TODO_ID]
    turn = ["--turn-instance-id", TURN_ID]
    route = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json"]

    def invoke(cwd, arguments):
        stdout = StringIO()
        with chdir(cwd), redirect_stdout(stdout):
            code = main(arguments)
        return code, read_cli_policy_payload(stdout.getvalue(), returncode=code)

    code, admitted = invoke(delivery, [*route, "quota", "should-run", "--codex-app",
                                       "--context-delivery", "off", *scope, *turn])
    assert code == 0 and admitted["normal_delivery_allowed"], admitted

    def unavailable_lock(**_):
        raise LockAcquireTimeoutError(
            incident={"operator_action": "retry the original writeback"},
            incident_recorded=False, incident_channel="fixture",
        )

    def refresh_for(workspace_arg: str) -> list[str]:
        return [
            "refresh-state", *scope, "--classification", "verified_worktree",
            "--delivery-batch-scale", "implementation", "--delivery-outcome", "outcome_progress",
            "--delivery-boundary", "in_flight_continuation", "--no-global-sync", "--suppress-external-sinks",
            "--delivery-workspace-path", workspace_arg, "--settle-turn", *turn,
        ]

    with monkeypatch.context() as fault:
        fault.setattr(refresh_command, "refresh_state_run", unavailable_lock)
        code, valid = invoke(project, [*route, *refresh_for("../producing workspace")])
        assert code == 1 and Path(valid["settlement_recovery"]["delivery_workspace_path"]).samefile(delivery)
        for illegal in (str(project), str(non_git), str(foreign_repo), str(foreign_worktree)):
            code, refused = invoke(project, [*route, *refresh_for(illegal)])
            assert code == 1 and refused["appended"] is False, (illegal, refused)
            assert "delivery_workspace_path" not in refused["settlement_recovery"], (illegal, refused)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_wrong_or_missing_child_workspace_retains_owed_command_for_exact_recovery(
    tmp_path, provider,
):
    project, runtime, registry, delivery = _repository_delivery(tmp_path, provider)
    binding = ["--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
               "--todo-id", TODO_ID, "--turn-instance-id", TURN_ID]
    rc, guard = _run_cli(registry, runtime, "quota", "should-run", "--codex-app", *binding, cwd=project)
    assert rc == 0, guard
    refresh = ["refresh-state", *binding, "--classification", "verified_worktree",
               "--delivery-batch-scale", "implementation", "--delivery-outcome", "outcome_progress",
               "--delivery-boundary", "in_flight_continuation", "--no-global-sync", "--suppress-external-sinks"]
    producing = [*refresh, "--delivery-workspace-path", str(delivery)]
    rc, original = _run_cli(registry, runtime, *producing, cwd=project)
    assert rc == 0 and _spend_run_count(runtime) == 0, original
    for workspace in (project, tmp_path / "missing"):
        rc, failed = _run_cli(registry, runtime, *refresh, "--delivery-workspace-path", str(workspace),
            "--settle-turn", "--settlement-receipt", cwd=project)
        assert rc != 0 and failed["ok"] is False, failed
        assert failed["settlement_progress"]["state"] == "spend_required"
        assert failed["settlement_identity"] == original["settlement_identity"]
        assert failed["settlement_owed"]["command"] == original["settlement_owed"]["command"]
        assert _spend_run_count(runtime) == 0
        if workspace == project:
            child = failed["quota_spend"]
            assert child["ok"] is False and child["appended"] is False
            workspace_guard = child["workspace_guard"]
            assert workspace_guard["action"] == "return_to_delivery_worktree"
            assert workspace_guard["current_workspace"] == "canonical_checkout"
            assert workspace_guard["blocks_delivery"] is True
            assert "workspace that produced" in workspace_guard["required_action"]
            assert child["before"]["selected_todo"]["todo_id"] == TODO_ID and child["after"] is None
    rc, recovered = _run_cli(registry, runtime, *producing, "--settle-turn", cwd=project)
    assert rc == 0, recovered
    assert recovered["settlement_progress"]["state"] == "settled"
    assert recovered["settlement_identity"] == original["settlement_identity"]
    assert _spend_run_count(runtime) == 1


@pytest.mark.skipif(os.name != "nt", reason="Exercises the native Windows PowerShell launcher")
@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_legacy_posix_quoted_powershell_launcher_fails_before_settlement(
    tmp_path, provider,
):
    powershell = shutil.which("pwsh") or shutil.which("powershell")
    assert powershell is not None
    project, runtime, registry = _write_fixture(tmp_path)
    _initialize_fixture_authority(project, runtime, provider=provider)
    marker = tmp_path / "launcher-started.txt"
    launcher = tmp_path / "candidate's launcher" / "loopx.ps1"
    launcher.parent.mkdir()
    python = sys.executable.replace("'", "''")
    marker_arg = str(marker).replace("'", "''")
    launcher.write_text(
        f"Set-Content -LiteralPath '{marker_arg}' -Value started\n"
        f"& '{python}' -m loopx.entrypoint @args\n"
        "exit $LASTEXITCODE\n",
        encoding="utf-8",
    )
    binding = ["--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
               "--todo-id", TODO_ID, "--turn-instance-id", TURN_ID]
    rc, guard = _run_cli(registry, runtime, "quota", "should-run", "--codex-app", *binding)
    assert rc == 0, guard
    identity = guard["heartbeat_receipt"]["settlement_identity"]
    prefix = ["-File", str(launcher), "--cli-bin", str(launcher), "--format", "json",
              "--registry", str(registry), "--runtime-root", str(runtime)]
    refresh = ["refresh-state", *binding, "--classification", "verified",
               "--delivery-batch-scale", "implementation", "--delivery-outcome", "outcome_progress",
               "--delivery-boundary", "in_flight_continuation", "--no-global-sync",
               "--suppress-external-sinks"]
    environment = {**os.environ, "PYTHONPATH": str(REPO_ROOT)}
    prepared = subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", *prefix, *refresh], cwd=project,
        env=environment, capture_output=True, timeout=60,
    )
    assert prepared.returncode == 0, (prepared.stdout, prepared.stderr)
    owed = json.loads(prepared.stdout)["settlement_owed"]
    assert marker.exists() and _spend_run_count(runtime) == 0
    marker.unlink()

    # Immutable baseline oracle: this is the exact POSIX rendering used by the
    # parent commit before host-aware PowerShell rendering was introduced.
    legacy_command = shlex.join(owed["command_argv"])
    legacy = subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", "-Command", legacy_command],
        cwd=project, env=environment, capture_output=True, timeout=60,
    )
    assert legacy.returncode != 0, (legacy.stdout, legacy.stderr)
    assert not marker.exists() and _spend_run_count(runtime) == 0

    repaired = subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", "-Command", owed["command"]],
        cwd=project, env=environment, capture_output=True, timeout=60,
    )
    assert repaired.returncode == 0, (repaired.stdout, repaired.stderr)
    result = json.loads(repaired.stdout)
    assert marker.exists()
    assert result["settlement_progress"]["state"] == "settled"
    assert result["settlement_identity"] == identity
    assert _spend_run_count(runtime) == 1


@pytest.mark.skipif(os.name != "nt", reason="Exercises the native Windows PowerShell launcher")
@pytest.mark.parametrize(
    ("provider", "composed", "relative_launcher"),
    [
        pytest.param("file", False, False, id="file-owed-quoted-launcher"),
        pytest.param("sqlite", False, True, id="sqlite-owed-relative-launcher"),
        pytest.param("file", True, True, id="file-composed-relative-launcher"),
        pytest.param("sqlite", True, False, id="sqlite-composed-quoted-launcher"),
    ],
)
def test_pinned_powershell_launcher_settles_original_turn_once(
    tmp_path, provider, composed, relative_launcher,
):
    powershell = shutil.which("pwsh")
    assert powershell is not None
    project, runtime, registry = _write_fixture(tmp_path)
    if relative_launcher:
        # A later argument needs quoting even though the executable does not.
        registry = registry.rename(registry.with_name("operator's O\u2019Neil registry.json"))
        launcher_arg = "./bin/loopx.ps1"
        launcher = project / launcher_arg
    else:
        launcher = tmp_path / "candidate's O\u2019Neil launcher" / "loopx.ps1"
        launcher_arg = str(launcher)
    _initialize_fixture_authority(project, runtime, provider=provider)
    launcher.parent.mkdir()
    shutil.copyfile(REPO_ROOT / "scripts/loopx.ps1", launcher)
    pointer = tmp_path / "current-release.json"
    pointer.write_text(
        json.dumps({"release_root": str(REPO_ROOT), "python": sys.executable}), encoding="utf-8",
    )
    binding = ["--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", TODO_ID, "--turn-instance-id", TURN_ID]
    rc, guard = _run_cli(registry, runtime, "quota", "should-run", "--codex-app", *binding)
    assert rc == 0, guard
    identity = guard["heartbeat_receipt"]["settlement_identity"]
    prefix = ["-File", launcher_arg, "--cli-bin", launcher_arg, "--format", "json",
              "--registry", str(registry), "--runtime-root", str(runtime)]
    refresh = ["refresh-state", *binding, "--classification", "verified", "--delivery-batch-scale", "implementation",
               "--delivery-outcome", "outcome_progress", "--delivery-boundary", "in_flight_continuation",
               "--no-global-sync", "--suppress-external-sinks"]

    def run(args):
        process = subprocess.run([powershell, "-NoProfile", "-NonInteractive", *args], cwd=project,
            env={**os.environ, "LOOPX_CURRENT_RELEASE_FILE": str(pointer)}, capture_output=True, timeout=60)
        assert process.returncode == 0, (process.stdout, process.stderr)
        result = json.loads(process.stdout)
        assert result["ok"] and result["settlement_identity"] == identity
        return result

    if composed:
        action = [*prefix, *refresh, "--settle-turn"]
    else:
        owed = run([*prefix, *refresh])["settlement_owed"]
        assert _spend_run_count(runtime) == 0
        action = ["-Command", owed["command"]]
    first = run(action)
    assert first["settlement_progress"]["state"] == "settled"
    assert _spend_run_count(runtime) == 1
    if not composed:
        argv = owed["command_argv"]
        assert argv[:3] == [launcher_arg, "--cli-bin", launcher_arg]
        assert argv[argv.index("--registry") + 1] == str(registry)
    replay = run(action)
    assert replay["idempotent_replay"]
    assert _spend_run_count(runtime) == 1


@pytest.mark.parametrize(("provider", "finish_todo"), [("file", False), ("sqlite", True)])
def test_same_turn_progress_or_completion_and_replay_without_extra_guard(
    tmp_path, monkeypatch, provider, finish_todo,
):
    monkeypatch.delenv("LOOPX_CONTEXT_DELIVERY", raising=False)
    project, runtime, registry = _write_fixture(tmp_path)
    _initialize_fixture_authority(project, runtime, provider=provider)
    rc, guard = _run_cli(registry, runtime, "quota", "should-run", "--codex-app",
        "--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--turn-instance-id", TURN_ID, cwd=project)
    assert rc == 0, guard
    plan = guard["interaction_contract"]["cli_channel"]["settlement_plan"]
    validation, writeback = plan["ordered_steps"][:2]
    assert validation["command_condition"] == "todo_deliverable_complete"
    assert " --delivery-boundary semantic_closeout " in writeback["semantic_closeout_command_template"]
    if finish_todo:
        rc, complete = _run_generated_cli(validation["command_template"].replace(
            "<validated evidence>", "Independent validation of the original deliverable."), registry_path=registry)
        assert rc == 0, complete
    vision = tmp_path / "vision.json"
    vision.write_text(json.dumps({
        "schema_version": "goal_vision_replan_contract_v0",
        "goal_id": GOAL_ID, "agent_id": AGENT_ID, "state": "vision_patch_proposed",
        "vision_patch": {"acceptance_summary": (
            "Original scoped validation completed; wider Goal remains open." if finish_todo else
            "Verified progress advances the original task; its remaining acceptance stays open.")},
        "path_delta": {"outcome": "continue", "prior_assumption": "The scoped deliverable needed validation.",
                       "observed_reality": (
                           "The original deliverable passed independent validation." if finish_todo else
                           "A bounded verified outcome advances work without completing the deliverable."),
                       "retained": ["Original requirements"], "evidence_refs": ["evidence:validation"]},
    }))
    command = writeback["semantic_closeout_command_template"]
    for key, value in {"<validated_progress>": "verified_slice", "<scale>": "implementation",
                       "<outcome>": "outcome_progress", "<file>": shlex.quote(str(vision))}.items():
        command = command.replace(key, value)
    words = shlex.split(command)
    assert words[words.index("--delivery-boundary") + 1] == "semantic_closeout"
    assert '--settle-turn' in words and '--settlement-receipt' in words
    command += " " + shlex.join(["--no-global-sync", "--suppress-external-sinks",
        "--delivery-workspace-path", str(project)])
    # A hostile ambient executable must not select another checkout/accounting owner.
    trap = tmp_path / "bin"
    trap.mkdir()
    (trap / "loopx").write_text("#!/bin/sh\nexit 73\n")
    (trap / "loopx").chmod(0o700)
    monkeypatch.setenv("PATH", str(trap) + ":" + __import__("os").environ["PATH"])
    for replay in (False, True):
        rc, result = _run_generated_cli(command, registry_path=registry)
        assert rc == 0, json.dumps(result, ensure_ascii=False)
        assert result["settlement_progress"]["state"] == "settled"
        assert result["settlement_identity"] == plan["identity"]
        receipts = result["settlement_result"]["receipts"]
        assert [row["step_kind"] for row in receipts] == ["validation", "durable_writeback", "quota_spend"], replay
        assert all(row["status"] == "committed" and row["effect_id"] == plan["identity"]["effect_id"]
                   for row in receipts)
        assert _spend_run_count(runtime) == 1
        assert result.get("idempotent_replay", False) is replay
    ordinary_args = [word for word in shlex.split(command)
                     if word not in {'--settle-turn', '--settlement-receipt'}]
    rc, ordinary = _run_generated_cli(shlex.join(ordinary_args), registry_path=registry)
    assert rc == 0 and ordinary["settlement_progress"]["state"] == "settled", ordinary
    assert [row["step_kind"] for row in ordinary["settlement_result"]["receipts"]] == [
        "validation", "durable_writeback"]
    assert _spend_run_count(runtime) == 1
    rc, todo = _run_cli(registry, runtime, "todo", "list", "--goal-id", GOAL_ID, "--todo-id", TODO_ID)
    assert rc == 0 and todo["todo"]["status"] == ("done" if finish_todo else "open")
    events = runtime / "goals" / GOAL_ID / "rollout-events.jsonl"
    if not events.exists():
        from loopx.rollout_event_log import rollout_event_log_path
        events = rollout_event_log_path(runtime, GOAL_ID)
    rows = [json.loads(line) for line in events.read_text().splitlines()]
    assert sum(row.get("event_kind") == "quota_should_run" for row in rows) == 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_failed_writeback_dry_run_and_missing_binding_cannot_spend(tmp_path, provider):
    project, runtime, registry = _write_fixture(tmp_path)
    _initialize_fixture_authority(project, runtime, provider=provider)
    binding = ["--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
               "--todo-id", TODO_ID, "--turn-instance-id", TURN_ID]
    rc, guard = _run_cli(registry, runtime, "quota", "should-run", "--codex-app", *binding)
    assert rc == 0, guard
    base = ["refresh-state", *binding, "--classification", "verified_slice",
            "--delivery-batch-scale", "implementation", "--delivery-outcome", "outcome_progress",
            "--no-global-sync", "--suppress-external-sinks", "--settle-turn"]
    rc, rejected = _run_cli(registry, runtime, *base, "--delivery-outcome", "surface_only", cwd=project)
    assert rc != 0 and _spend_run_count(runtime) == 0, rejected
    rc, bad_path = _run_cli(registry, runtime, *base,
        "--delivery-workspace-path", "~loopx-missing-fixture-user", cwd=project)
    assert rc != 0 and bad_path["ok"] is False and _spend_run_count(runtime) == 0, bad_path
    rc, preview = _run_cli(
        registry, runtime, *base, "--delivery-boundary", "in_flight_continuation", "--dry-run", cwd=project,
    )
    assert rc == 0 and preview["dry_run"] and _spend_run_count(runtime) == 0, preview
    # Invalid vision fails before writeback; no direct-debit bypass is allowed.
    invalid = tmp_path / "invalid.json"
    invalid.write_text(json.dumps({"goal_id": GOAL_ID, "agent_id": AGENT_ID,
        "vision_patch": {"acceptance_summary": "x" * 421}}))
    rc, checkpoint = _run_cli(registry, runtime, *base, "--delivery-boundary", "semantic_closeout",
                              "--agent-vision-json", str(invalid), cwd=project)
    assert rc != 0 and _spend_run_count(runtime) == 0, checkpoint
    rc, missing = _run_cli(registry, runtime, "refresh-state", "--goal-id", GOAL_ID, "--settle-turn", cwd=project)
    assert rc != 0 and "exactly one" in missing["error"] and _spend_run_count(runtime) == 0


@pytest.mark.parametrize(("provider", "decision"), [("file", "replan"), ("sqlite", "semantic_closeout")])
def test_fresh_turn_honors_the_written_route_and_keeps_unfinished_requirements(
    tmp_path, provider, decision,
):
    project, runtime, registry = _write_fixture(tmp_path)
    state = project / f".codex/goals/{GOAL_ID}/ACTIVE_GOAL_STATE.md"
    state.write_text(state.read_text() + f"\n- [ ] [P0] Verify the independent remaining acceptance gap.\n"
        f"  <!-- loopx:todo todo_id=todo_independent_gap status=open claimed_by={AGENT_ID} task_class=advancement_task action_kind=validate -->\n")
    _initialize_fixture_authority(project, runtime, provider=provider)
    binding = ["--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", TODO_ID, "--turn-instance-id", TURN_ID]
    rc, guard = _run_cli(registry, runtime, "quota", "should-run", "--codex-app", *binding)
    assert rc == 0, guard
    vision = tmp_path / "vision.json"
    vision.write_text(json.dumps({
        "goal_id": GOAL_ID, "agent_id": AGENT_ID, "state": "vision_patch_proposed",
        "vision_patch": {"acceptance_summary": "Scoped experiment is answered; independent acceptance remains."},
        "path_delta": {"outcome": "replan" if decision == "replan" else "continue",
            "prior_assumption": "The experiment could identify useful defects.",
            "observed_reality": "The scoped experiment is answered with retained evidence.",
            "retained": ["All original acceptance requirements"], "evidence_refs": ["evidence:scoped-result"]},
    }))
    rc, result = _run_cli(registry, runtime, "refresh-state", *binding,
        "--classification", "experiment_answered", "--delivery-batch-scale", "implementation",
        "--delivery-outcome", "outcome_progress", "--delivery-boundary",
        "semantic_closeout",
        "--agent-vision-json", str(vision), "--no-global-sync", "--suppress-external-sinks", "--settle-turn",
        cwd=project)
    assert rc == 0, result
    rc, next_turn = _run_cli(registry, runtime, "quota", "should-run", "--codex-app",
        "--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--turn-instance-id", "next-route")
    assert rc == 0, next_turn
    assert next_turn["selected_todo"]["todo_id"] == "todo_independent_gap"
    assert next_turn["selected_todo"].get("selected_by") != "in_flight_todo"
    rc, original = _run_cli(registry, runtime, "todo", "list", "--goal-id", GOAL_ID, "--todo-id", TODO_ID)
    assert rc == 0 and original["todo"]["status"] == "open"
    assert "Validate and settle the selected delivery" in original["todo"]["text"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_execution_evidence_uses_explicit_finding_binding_in_settlement(tmp_path, provider):
    from loopx.capabilities.explore.result_log import explore_result_log_path
    from loopx.configure_goal import configure_goal

    project, runtime, registry = _write_fixture(tmp_path)
    configure_goal(registry_path=registry, goal_id=GOAL_ID, execute=True, explore_mode="evidence")
    _initialize_fixture_authority(project, runtime, provider=provider)
    binding = ["--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", TODO_ID, "--turn-instance-id", TURN_ID]
    rc, entry = _run_cli(registry, runtime, "quota", "should-run", "--codex-app", *binding,
        "--context-delivery", "on", "--decision-output-dir", str(tmp_path / "capture"), cwd=project)
    assert rc == 0 and entry["schema_version"] == "context_capture_navigation_v1", entry
    rc, detail = _run_cli(registry, runtime, "quota", "context-read", "--reference-file",
        entry["recovery"]["reference_file"], "--select", "/interaction_contract/cli_channel/settlement_plan",
        "--page-bytes", "24000", "--max-page-output-bytes", "64000", cwd=project)
    assert rc == 0 and detail["eof"], detail
    plan = json.loads(detail["content"])["selections"][0]["value"]
    writeback = next(step for step in plan["ordered_steps"] if step["kind"] == "durable_writeback")
    assert writeback["optional_attachments"][0]["summary_only"] is True
    assert "explore turn-context" in writeback["optional_attachments"][0]["cold_read_command"]
    rc, detail_entry = _run_cli(registry, runtime, "quota", "should-run", "--codex-app",
        *binding, "--context-delivery", "off", "--include-detail", "vision", cwd=project)
    assert rc == 0, detail_entry
    detail_writeback = next(step for step in detail_entry["interaction_contract"]["cli_channel"]["settlement_plan"]["ordered_steps"]
                            if step["kind"] == "durable_writeback")

    refs = ["result:probe", "source:" + "e" * 64]
    revision = "dataset:" + "d" * 64
    observation = {"schema_version": "explore_execution_observation_v0",
        "candidate_sha256": "c" * 64, "input_revision": revision,
        "planned_method_id": "initial", "executed_method_id": "revised",
        "change_reason": "A boundary check selected the revised method.",
        "elapsed_seconds": 0.125, "limit_seconds": 10, "search_iterations": 2,
        "stop_reason": "iteration_limit", "evidence_refs": sorted(refs),
        "result_ref": refs[0], "result_candidate_sha256": "c" * 64}
    vision = tmp_path / "vision.json"
    packet = {"schema_version": "goal_vision_replan_contract_v0", "state": "vision_patch_proposed",
        "vision_patch": {"acceptance_summary": "The bounded execution has a reproducible result."},
        "path_delta": {"schema_version": "goal_path_delta_v0", "outcome": "continue",
            "prior_assumption": "The first method could cover the boundary.",
            "observed_reality": "The revised method handled the boundary case.",
            "retained": ["Validate the remaining cases."],
            "evidence_refs": [*refs, ".loopx/evidence/probe.json"]},
        "explore_result": {"schema_version": "explore_result_from_path_delta_v0",
            "question": "Which method handles the boundary?", "applicability": "Synthetic boundary case only",
            "input_revision": revision, "status": "confirmed", "evidence_refs": refs}}
    command = writeback["semantic_closeout_command_template"]
    for key, value in {"<validated_progress>": "verified_slice", "<scale>": "implementation",
                       "<outcome>": "outcome_progress", "<file>": shlex.quote(str(vision))}.items():
        command = command.replace(key, value)
    if "--settle-turn" not in shlex.split(command):
        command += " --settle-turn --settlement-receipt"
    command += " --no-global-sync --suppress-external-sinks"

    packet["explore_result"]["execution_observation"] = {**observation, "input_revision": "foreign-input"}
    vision.write_text(json.dumps(packet))
    rc, rejected = _run_generated_cli(command, registry_path=registry, cwd=project)
    assert rc == 1 and rejected["appended"] is False, rejected
    assert "execution observation must retain this finding's input revision" in rejected["error"], rejected
    log = explore_result_log_path(runtime, GOAL_ID)
    assert _spend_run_count(runtime) == 0 and not log.exists()

    compact = {key: value for key, value in observation.items() if key != "input_revision"}
    compact.update(schema_version="explore_execution_from_finding_v0", evidence_refs="finding")
    packet["explore_result"]["execution_observation"] = compact
    vision.write_text(json.dumps(packet))
    rc, settled = _run_generated_cli(command, registry_path=registry, cwd=project)
    assert rc == 0 and settled["settlement_progress"]["state"] == "settled", settled.get("error", settled)
    assert settled["settlement_identity"] == plan["identity"]
    assert settled["quota_spend"]["ok"] and "settlement_owed" not in settled

    example = detail_writeback["optional_attachments"][0]["optional_execution_observation_example"]
    assert example["execution_observation"]["schema_version"] == compact["schema_version"]
    assert compact["schema_version"] not in json.dumps(entry)
    assert settled["explore_result"]["execution_observation"] == observation
    rc, context = _run_cli(registry, runtime, "explore", "turn-context", "--goal-id", GOAL_ID,
                          "--agent-id", AGENT_ID, cwd=project)
    assert rc == 0 and context["graph"]["writeback_results"][0]["execution_observation"] == observation
    before = log.read_bytes()
    rc, replay = _run_generated_cli(command, registry_path=registry, cwd=project)
    assert rc == 0 and replay["idempotent_replay"] and replay["settlement_identity"] == plan["identity"], replay
    assert _spend_run_count(runtime) == 1 and log.read_bytes() == before


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_owed_command_checks_child_receipts_or_recovers_without_another_debit(tmp_path, monkeypatch, provider):
    from unittest.mock import Mock

    from loopx.cli_commands import refresh_settlement

    project, runtime, registry = _write_fixture(tmp_path)
    _initialize_fixture_authority(project, runtime, provider=provider)
    binding = ["--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", TODO_ID, "--turn-instance-id", TURN_ID]
    rc, guard = _run_cli(registry, runtime, "quota", "should-run", "--codex-app", *binding)
    assert rc == 0, guard
    rc, original = _run_cli(registry, runtime, "refresh-state", *binding, "--classification", "verified",
        "--delivery-batch-scale", "implementation", "--delivery-outcome", "outcome_progress",
        "--delivery-boundary", "in_flight_continuation", "--no-global-sync", "--suppress-external-sinks",
        cwd=project)
    assert rc == 0 and _spend_run_count(runtime) == 0, original

    real_run = subprocess.run
    real_read = refresh_settlement.read_heartbeat_settlement
    committed = None
    readbacks = []

    def observe_readback(*args, **kwargs):
        readbacks.append(kwargs["turn_instance_id"])
        return real_read(*args, **kwargs)

    def lose_response(command, **kwargs):
        nonlocal committed
        assert committed is None
        committed = real_run(command, **kwargs)
        assert committed.returncode == 0
        raise OSError("Synthetic response loss after the real commitment")

    def settle(payload):
        readbacks.clear()
        refresh_settlement.settle_refreshed_turn(payload, registry_path=registry,
            runtime_root=runtime, goal_id=GOAL_ID, agent_id=AGENT_ID, todo_id=TODO_ID,
            replan_obligation_id=None, turn_instance_id=TURN_ID, goal_ref=None)

    monkeypatch.setattr(refresh_settlement, "read_heartbeat_settlement", observe_readback)
    monkeypatch.setattr(refresh_settlement.subprocess, "run", Mock(side_effect=AssertionError("unexpected debit")))
    wrong = copy.deepcopy(original)
    wrong["settlement_owed"]["command"] = wrong["settlement_owed"]["command"].replace(TURN_ID, "different-turn")
    settle(wrong)
    assert not wrong["ok"] and readbacks == [TURN_ID] and _spend_run_count(runtime) == 0
    foreign = copy.deepcopy(original)
    owed = foreign["settlement_owed"]
    argv = owed.get("command_argv") or shlex.split(owed["command"])
    argv = ["foreign-loopx", *argv[1:]]
    if "command_argv" in owed:
        owed["command_argv"] = argv
    owed["command"] = refresh_settlement.render_owed_host_command(argv)
    settle(foreign)
    assert not foreign["ok"] and "current CLI route" in foreign["error"]
    assert readbacks == [TURN_ID] and _spend_run_count(runtime) == 0

    monkeypatch.setattr(refresh_settlement.subprocess, "run", lose_response)
    recovered = copy.deepcopy(original)
    settle(recovered)
    assert recovered["ok"] and recovered["settlement_progress"]["state"] == "settled", recovered
    assert "Synthetic response loss" in recovered["quota_spend"]["transport_warning"]
    assert readbacks == [TURN_ID] and _spend_run_count(runtime) == 1
    assert committed is not None

    # Vary only the response delivered to the parent. Each copy starts from
    # the original writeback and the same real, freshly appended debit.
    for response in ("complete", "missing_receipt", "wrong_turn", "wrong_writeback", "wrong_event", "wrong_effect"):
        child = json.loads(committed.stdout)
        receipts = child["settlement_result"]["receipts"]
        if response == "missing_receipt":
            receipts.pop()
        elif response == "wrong_turn":
            child["settlement_identity"]["turn_instance_id"] = "different-turn"
        elif response == "wrong_writeback":
            receipts[1]["source_ref"] = "rollout_event:foreign-writeback"
        elif response == "wrong_event":
            child["rollout_event"]["event_id"] = "different-event"
        elif response == "wrong_effect":
            receipts[-1]["effect_id"] = "different-effect"
        deliver = Mock(return_value=subprocess.CompletedProcess(committed.args, 0, json.dumps(child)))
        monkeypatch.setattr(refresh_settlement.subprocess, "run", deliver)
        result = copy.deepcopy(original)
        settle(result)
        deliver.assert_called_once()
        assert deliver.call_args.args == (committed.args,), response
        assert readbacks == ([] if response == "complete" else [TURN_ID]), response
        assert result["ok"] and result["settlement_progress"]["state"] == "settled", result
        assert result["settlement_result"] == recovered["settlement_result"], response
        assert _spend_run_count(runtime) == 1

    monkeypatch.setattr(refresh_settlement.subprocess, "run", real_run)
    replay = copy.deepcopy(original)
    settle(replay)
    assert replay["ok"] and replay["quota_spend"]["idempotent_replay"] and _spend_run_count(runtime) == 1
    assert readbacks == [TURN_ID]
    assert recovered["settlement_result"] == replay["settlement_result"]


@pytest.mark.parametrize(("provider", "interleaving"), [
    pytest.param("file", "once", id="one-conflict-file"),
    pytest.param("sqlite", "persistent", id="persistent-conflict-sqlite"),
    pytest.param("file", "other_settles_before_readback", id="concurrent-settlement-file"),
    pytest.param("sqlite", "lock_once", id="launch-contention-sqlite"),
    pytest.param("file", "lock_once", id="launch-contention-file"),
    pytest.param("file", "lock_commit_once", id="commit-contention-file"),
    pytest.param("file", "lock_persistent", id="persistent-lock-file"),
    pytest.param("sqlite", "lock_other", id="unrelated-lock-sqlite"),
    pytest.param("sqlite", "lock_paid", id="after-spend-sqlite"),
])
def test_combined_settlement_recovers_only_one_rejected_index_write(
    tmp_path, monkeypatch, provider, interleaving,
):
    from contextlib import redirect_stdout
    from io import StringIO
    from types import SimpleNamespace

    from loopx.cli_commands import refresh_settlement
    from loopx.entrypoint import main

    project, runtime, registry = _write_fixture(tmp_path)
    if interleaving == "other_settles_before_readback":
        configuration = json.loads(registry.read_text())
        configuration["goals"][0]["quota"]["allowed_slots"] = 4
        registry.write_text(json.dumps(configuration))
    _initialize_fixture_authority(project, runtime, provider=provider)
    route = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json"]
    binding = ["--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", TODO_ID,
               "--turn-instance-id", TURN_ID]
    rc, guard = _run_cli(registry, runtime, "quota", "should-run", "--codex-app", *binding, cwd=project)
    assert rc == 0, guard
    identity = guard["heartbeat_receipt"]["settlement_identity"]
    attempts = []

    def concurrent_child(argv, **kwargs):
        attempts.append(argv)
        original_argv = argv
        lock = interleaving.startswith("lock_")
        reject = interleaving not in {"once", "lock_once", "lock_commit_once"} or len(attempts) == 1
        if reject and interleaving == "lock_once":
            # Block the real standalone admission before preview. The child
            # must supply the waiter operation, not the test.
            interleave = """
from loopx.control_plane.goals import first_party_host_admission as host
from loopx.file_lock import exclusive_file_lock
def contend(path, *, operation):
    with exclusive_file_lock(path, operation="native_conversation_turn_launch"):
        with exclusive_file_lock(path, operation=operation, timeout_seconds=0):
            raise AssertionError("lock not contested")
host.host_registry_snapshot = contend
"""
        elif reject and lock:
            # Contend inside the actual child after preview, with a zero wait
            # instead of spending five seconds at each lock boundary.
            interleave = f"""
from loopx.control_plane.quota import slot_accounting
from loopx.file_lock import exclusive_file_lock
commit = slot_accounting.record_quota_slot_spend_from_preview
def contend(preview, status, **kwargs):
    if {interleaving == "lock_paid"}:
        commit(preview, status, **kwargs)
    target = kwargs["registry_path"]
    with exclusive_file_lock(target, operation="native_conversation_turn_launch"):
        with exclusive_file_lock(target, operation={"other" if interleaving == "lock_other" else "quota_spend_commit"!r}, timeout_seconds=0):
            raise AssertionError("lock not contested")
slot_accounting.record_quota_slot_spend_from_preview = contend
"""
        elif reject:
            competing = [*argv[:5], *route, "quota", "spend-slot", "--execute",
                         "--source", "controller", "--goal-id", GOAL_ID, "--agent-id", AGENT_ID]
            # Inject another real CLI debit after the original preview.
            # The rest of the child runs the unmodified package entry point.
            interleave = f"""
import json
import subprocess
from loopx.control_plane.quota import slot_accounting
commit = slot_accounting.record_quota_slot_spend_from_preview
def commit_after_competitor(preview, status, **kwargs):
    result = subprocess.run({competing!r}, capture_output=True, text=True, check=True)
    assert json.loads(result.stdout)["appended"] is True, result.stdout
    return commit(preview, status, **kwargs)
slot_accounting.record_quota_slot_spend_from_preview = commit_after_competitor
"""
        if reject:
            entry = argv[3].replace("import runpy;", interleave + "\nimport runpy;", 1)
            argv = [*argv[:3], entry, *argv[4:]]
        result = subprocess.run(argv, **kwargs)
        if reject:
            failure = json.loads(result.stdout)
            assert result.returncode == 1, failure
            if lock:
                assert failure["error_code"] == "lock_acquire_timeout", failure
            else:
                assert failure["error_code"] == "index_digest_conflict" and not failure["appended"]
        if interleaving == "other_settles_before_readback" and len(attempts) == 2:
            # The second child has definitively lost its own CAS. A separate
            # invocation now pays the same original Turn before the parent's
            # authoritative receipt readback.
            concurrent = subprocess.run(original_argv, **kwargs)
            recovered = json.loads(concurrent.stdout)
            assert concurrent.returncode == 0 and recovered["appended"] and recovered["settlement_identity"] == identity
        return result

    refresh = ["refresh-state", *binding, "--classification", "verified",
        "--delivery-batch-scale", "implementation", "--delivery-outcome", "outcome_progress",
        "--delivery-boundary", "in_flight_continuation", "--no-global-sync", "--suppress-external-sinks",
        "--settle-turn", "--settlement-receipt"]
    stdout = StringIO()
    with monkeypatch.context() as patch, redirect_stdout(stdout):
        patch.chdir(project)
        patch.setattr(refresh_settlement, "subprocess", SimpleNamespace(
            run=concurrent_child, TimeoutExpired=subprocess.TimeoutExpired))
        rc = main([*route, *refresh])
    outcome = json.loads(stdout.getvalue())
    expected_attempts = 1 if interleaving in {"lock_other", "lock_paid"} else 2
    assert attempts == [attempts[0]] * expected_attempts, outcome
    assert outcome["settlement_identity"] == identity and outcome["appended"]
    assert _heartbeat_receipt_count(runtime, TURN_ID) == 1
    expected_spends = {"lock_once": 1, "lock_commit_once": 1, "lock_paid": 1, "lock_other": 0, "lock_persistent": 0,
                       "other_settles_before_readback": 3}.get(interleaving, 2)
    assert _spend_run_count(runtime) == expected_spends
    receipts = outcome["settlement_result"]["receipts"]
    assert all(row["effect_id"] == identity["effect_id"] for row in receipts)
    if interleaving == "lock_paid":
        assert rc == 1 and outcome["quota_spend"]["error_code"] == "lock_acquire_timeout"
        # The index was written but the rollout receipt was not. No automatic
        # retry: only the original receipt repair can confirm the debit.
        owed = outcome["settlement_owed"]
        assert owed["effect_id"] == identity["effect_id"]
        code, repair = _run_generated_cli(owed["command"], registry_path=registry, cwd=project)
        assert code == 0 and repair["settlement_progress"]["state"] == "settled", repair
        assert _spend_run_count(runtime) == 1
    elif interleaving in {"persistent", "lock_persistent", "lock_other"}:
        assert rc == 1 and outcome["settlement_progress"]["state"] == "spend_required", outcome
        assert outcome["quota_spend"]["error_code"] == (
            "index_digest_conflict" if interleaving == "persistent" else "lock_acquire_timeout")
        assert [row["step_kind"] for row in receipts] == ["validation", "durable_writeback"]
        owed = outcome["settlement_owed"]
        assert owed["effect_id"] == identity["effect_id"] and owed["kind"] == "quota_spend"
    else:
        assert rc == 0 and outcome["settlement_progress"]["state"] == "settled", outcome
        assert [row["step_kind"] for row in receipts] == ["validation", "durable_writeback", "quota_spend"]
        if interleaving == "other_settles_before_readback":
            assert outcome.get("settlement_owed") is None
            assert outcome["quota_spend"]["ok"] and outcome["quota_spend"]["idempotent_replay"]
            assert outcome["quota_spend"]["appended"] is False
        rc, replay = _run_cli(registry, runtime, *refresh, cwd=project)
        assert rc == 0 and replay["idempotent_replay"] and replay["settlement_result"]["receipts"] == receipts
        assert _spend_run_count(runtime) == expected_spends


@pytest.mark.parametrize(
    ("provider", "omit_boundary"),
    [
        pytest.param("file", True, id="default_boundary-file"),
        pytest.param("sqlite", False, id="in_flight_boundary-sqlite"),
    ],
)
def test_persistent_unthrottled_settle_turn_conflict_recovers_via_should_run(
    tmp_path, monkeypatch, provider, omit_boundary,
):
    from contextlib import redirect_stdout
    from io import StringIO
    from types import SimpleNamespace
    import shlex
    import subprocess

    from loopx.cli_commands import refresh_settlement
    from loopx.entrypoint import main

    project, runtime, registry = _write_fixture(tmp_path)
    reg_data = json.loads(registry.read_text(encoding="utf-8"))
    reg_data["goals"][0]["quota"]["allowed_slots"] = 10
    registry.write_text(json.dumps(reg_data, indent=2), encoding="utf-8")
    _initialize_fixture_authority(project, runtime, provider=provider)
    route = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json"]
    binding = ["--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", TODO_ID,
               "--turn-instance-id", TURN_ID]
    rc, guard = _run_cli(registry, runtime, "quota", "should-run", "--codex-app", *binding, cwd=project)
    assert rc == 0, guard
    identity = guard["heartbeat_receipt"]["settlement_identity"]
    attempts = []

    def persistent_conflict_child(argv, **kwargs):
        attempts.append(argv)
        competing = [*argv[:5], *route, "quota", "spend-slot", "--execute",
                     "--source", "controller", "--goal-id", GOAL_ID, "--agent-id", AGENT_ID]
        interleave = f"""
import json
import subprocess
from loopx.control_plane.quota import slot_accounting
commit = slot_accounting.record_quota_slot_spend_from_preview
def commit_after_competitor(preview, status, **kwargs):
    result = subprocess.run({competing!r}, capture_output=True, text=True, check=True)
    assert json.loads(result.stdout)["appended"] is True, result.stdout
    return commit(preview, status, **kwargs)
slot_accounting.record_quota_slot_spend_from_preview = commit_after_competitor
"""
        entry = argv[3].replace("import runpy;", interleave + "\nimport runpy;", 1)
        result = subprocess.run([*argv[:3], entry, *argv[4:]], **kwargs)
        failure = json.loads(result.stdout)
        assert result.returncode == 1 and failure["error_code"] == "index_digest_conflict", failure
        assert failure["appended"] is False
        return result

    refresh = ["refresh-state", *binding, "--classification", "verified",
               "--delivery-batch-scale", "implementation", "--delivery-outcome", "outcome_progress",
               *([] if omit_boundary else ["--delivery-boundary", "in_flight_continuation"]),
               "--no-global-sync", "--suppress-external-sinks", "--settle-turn", "--settlement-receipt"]
    stdout = StringIO()
    with monkeypatch.context() as patch, redirect_stdout(stdout):
        patch.chdir(project)
        patch.setattr(refresh_settlement, "subprocess", SimpleNamespace(
            run=persistent_conflict_child, TimeoutExpired=subprocess.TimeoutExpired))
        rc = main([*route, *refresh])
    outcome = json.loads(stdout.getvalue())
    assert rc == 1 and len(attempts) == 2 and attempts[0] == attempts[1], outcome
    assert outcome["settlement_progress"]["state"] == "spend_required", outcome
    owed_command = outcome["settlement_owed"]["command"]
    assert _spend_run_count(runtime) == 2

    for extra in (
        ["--codex-app", "--todo-id", TODO_ID],
        ["--codex-app"],
        ["--runtime-profile", "generic_cli"],
        [],
    ):
        rc, rerun = _run_cli(
            registry, runtime, "quota", "should-run",
            "--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
            "--turn-instance-id", TURN_ID, *extra, cwd=project,
        )
        assert rc == 0, (extra, rerun)
        assert rerun["decision"] == "unsettled_host_turn_recovery", (extra, rerun)
        assert rerun["effective_action"] == "unsettled_host_turn_recovery", (extra, rerun)
        assert rerun["unsettled_host_turn_recovery"]["repair"] == "quota_spend", (extra, rerun)
        assert rerun["settlement_progress"]["state"] == "spend_required", (extra, rerun)
        assert rerun["settlement_owed"]["command"] == owed_command, (extra, rerun)
        assert rerun["interaction_contract"]["cli_channel"]["next_cli_actions"] == [owed_command]

    settled_out = StringIO()
    with monkeypatch.context() as patch, redirect_stdout(settled_out):
        patch.chdir(project)
        rc_retry = main(shlex.split(owed_command)[1:])
    assert rc_retry == 0
    settled = json.loads(settled_out.getvalue())
    assert settled["appended"] is True, settled
    assert settled["settlement_progress"]["state"] == "settled", settled
    assert settled["settlement_identity"] == identity, settled
    assert _spend_run_count(runtime) == 3


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_paid_checkpoint_recovers_through_original_runtime_alias(tmp_path, monkeypatch, provider):
    from loopx.cli_commands.refresh_settlement import present_settled_refresh
    from loopx.control_plane.turn_driver import decision_capture

    project, root, registry = _write_fixture(tmp_path, provider=provider)
    runtime = tmp_path / "runtime-alias"
    try:
        runtime.symlink_to(root, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"directory aliases unavailable: {exc}")
    binding = ("--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", TODO_ID,
               "--turn-instance-id", TURN_ID)
    rc, guard = _run_cli(registry, runtime, "quota", "should-run", "--codex-app", *binding, cwd=project)
    assert rc == 0 and guard["should_run"], guard
    identity = guard["heartbeat_receipt"]["settlement_identity"]
    delivery = ("refresh-state", *binding, "--classification", "verified_slice",
                "--delivery-batch-scale", "implementation", "--delivery-outcome", "outcome_progress",
                "--delivery-boundary", "semantic_closeout", "--no-global-sync", "--suppress-external-sinks",
                "--settle-turn", "--settlement-receipt")
    rc, paid = _run_cli(registry, runtime, *delivery,
        "--vision-unchanged-reason", "Keep prior acceptance.", cwd=project)
    assert rc == 0 and paid["ok"] and paid["settlement_identity"] == identity, paid
    progress = paid["settlement_progress"]
    assert progress["state"] == "settled" and progress["checkpoint_recovery_required"] is True
    assert _spend_run_count(root) == 1
    rc, context = _run_generated_cli(progress["checkpoint_context_command"], registry_path=registry, cwd=project)
    assert rc == 0 and context["settlement_identity"] == identity, context
    supplement = (*delivery, "--checkpoint-read-context", context["read_context_id"],
                  "--vision-acceptance", "The independently verified slice advances the current route.",
                  "--vision-summary", "Keep remaining work open.")
    rc, repaired = _run_cli(registry, runtime, *supplement, cwd=project)
    assert rc == 0 and repaired["vision_checkpoint"]["satisfied"], repaired.get("error", repaired)
    assert repaired["settlement_identity"] == identity
    assert not repaired["settlement_progress"].get("checkpoint_recovery_required")
    rc, replay = _run_cli(registry, runtime, *supplement, cwd=project)
    assert rc == 0 and replay["idempotent_replay"] and replay["settlement_identity"] == identity, replay
    assert _spend_run_count(root) == 1
    key = "checkpoint_context_command"
    if decision_capture.private_capture_supported():
        assert key in paid["instruction"] and key not in repaired["instruction"]
    with monkeypatch.context() as patch:
        patch.setattr(decision_capture, "private_capture_supported", lambda: False)
        view = present_settled_refresh({"ok": True, "settlement_progress": progress}, runtime_root=runtime)
        assert key in json.dumps(view["result_delivery_error"])
