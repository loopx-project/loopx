"""A visible rollout receipt may still be awaiting durable acknowledgement."""

import errno
import json
import os
import subprocess
from functools import partial
from pathlib import Path

import pytest
from test_quota_authority_settlement_journey import (
    _execute,
    _guard,
    _refresh,
    cli,
    rollout_event_log_path,
)

from loopx.cli_commands import turn_settlement_probes as probes
from loopx.cli_rollout import turn_rollout_identity_fields
from loopx.rollout_event_log import append_rollout_event_once


@pytest.mark.skipif(os.name != "posix", reason="directory sync is POSIX-only")
@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("directory", [False, True])
def test_turn_retry_requires_rollout_sync(tmp_path, monkeypatch, provider, directory):
    project, runtime, registry = cli._write_fixture(tmp_path)
    cli._initialize_fixture_authority(project, runtime, provider=provider)
    assert _guard(project, runtime, registry)[0] == 0
    code, refresh = _refresh(
        project, runtime, registry, "--delivery-boundary", "in_flight_continuation"
    )
    assert code == 0
    command = refresh["settlement_owed"]["command"]
    log = rollout_event_log_path(runtime, cli.GOAL_ID)
    index = log.parent / "runs" / "index.jsonl"
    original = os.fsync
    observations = []

    def attempt(fault, operation, acknowledged):
        result, synced = _receipt_attempt(monkeypatch, log, "quota_spend", fault, operation)
        ack = acknowledged(result)
        events = [json.loads(line) for line in log.read_bytes().splitlines()]
        rows = [event for event in events if event["event_kind"] == "quota_spend"]
        debits = cli._spend_run_count(runtime)
        assert len(rows) == debits == 1
        assert rows[0]["run_id"] == cli.TURN_ID
        observations.append(
            f"⟨{log in synced}, {log.parent in synced}, {ack}, {debits}, {len(rows)}⟩".lower()
        )
        assert ack is (fault is None)
        if fault:
            assert synced == ([log] if directory else [])
        else:
            assert synced == [log, log.parent]
        return result

    def run(fault):
        code, reply = attempt(
            fault, partial(_execute, command, project, runtime, registry),
            lambda result: result[1]["ok"],
        )
        assert reply["ok"] is (code == 0)
        if fault:
            assert reply["receipt_repair_required"] and not reply.get("receipt_repaired")
        else:
            assert reply["idempotent_replay"] is True
        return reply["settlement_identity"]

    fault = log.parent if directory else log
    identity = run(fault)
    before = index.read_bytes(), log.read_bytes()
    # A competing repair that already passed its precheck finds a complete
    # row under the append lock. It must confirm that row before returning.
    receipt = next(
        row for row in map(json.loads, before[1].splitlines())
        if row["event_kind"] == "quota_spend"
    )
    fields = turn_rollout_identity_fields(
        goal_ref=receipt.get("goal_ref"), include_todo=bool(receipt.get("todo_id"))
    )

    def fail_duplicate(fd):
        if os.path.samestat(os.fstat(fd), fault.stat()):
            raise OSError(errno.EIO, "duplicate receipt sync failed")
        original(fd)

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", fail_duplicate)
        with pytest.raises(OSError, match="duplicate receipt sync failed"):
            append_rollout_event_once(log, receipt, identity_fields=fields)

    resolvers = []
    effect = identity["effect_id"] + "#quota_spend"

    def committed(result):
        return result["kind"] == "committed"

    for confirmation in (False, True):
        resolve = _resolvers(registry, runtime, identity, receipt, confirmation)[2]
        probe = partial(resolve, effect)
        assert attempt(fault, probe, committed)["kind"] == "unknown"
        resolvers.append(probe)
    assert run(fault) == identity
    assert before == (index.read_bytes(), log.read_bytes())

    # The next admission uses the same log. Its own visible but unsynced
    # guard must not authorize either initial delivery or a replay.
    wake = partial(_guard, project, runtime, registry, turn_id="next-turn")

    def admitted(result):
        return result[1]["should_run"]

    for _ in range(2):
        code, guard = attempt(fault, wake, admitted)
        assert code != 0 and guard["heartbeat_receipt"]["status"] == "write_failed"
    retained = log.read_bytes()
    assert retained.startswith(before[1])
    assert run(None) == identity
    for probe in resolvers:
        assert attempt(None, probe, committed)["payload"]["ok"] is True
    code, guard = attempt(None, wake, admitted)
    assert code == 0 and guard["should_run"] is True
    assert index.read_bytes() == before[0]
    assert log.read_bytes() == retained
    assert sum(
        row["event_kind"] == "quota_should_run" and row.get("run_id") == "next-turn"
        for row in map(json.loads, retained.splitlines())
    ) == 1
    _check_attempts(observations)


def _check_attempts(observations, *, writeback=False):
    if os.environ.get("LOOPX_TEST_NATIVE_LEAN") == "1":
        model = cli.REPO_ROOT / "regression" / "RolloutDurability.lean"
        rows = f"[{', '.join(observations)}]"
        proposition = f"writebacks 0 {rows}" if writeback else f"{rows}.all valid"
        subprocess.run(
            ["lean", "-DwarningAsError=true", "--stdin"],
            input=model.read_text(encoding="utf-8") + "\nopen RolloutSync\n"
            + f"example : {proposition} = true := by decide\n",
            text=True, check=True, timeout=90,
        )


def _resolvers(registry, runtime, identity, receipt, confirmation=False, *, repair=False):
    from loopx.cli_rollout import append_cli_rollout_event

    bound = probes.resolve_turn_settlement_identity(
        {"settlement_plan": {"identity": identity}}, goal_id=cli.GOAL_ID,
        agent_id=cli.AGENT_ID, selected_todo={"todo_id": cli.TODO_ID},
    )

    def append(*args, **kwargs):
        if not repair:
            pytest.fail("unexpected receipt repair")
        probes.append_turn_settlement_event(
            *args, **kwargs, goal_id=cli.GOAL_ID, registry_path=registry, runtime_root=runtime,
            runtime_root_arg=str(runtime), goal_ref=receipt.get("goal_ref"), settlement_identity=bound,
            append_cli_rollout_event=append_cli_rollout_event,
        )

    return probes.build_turn_settlement_resolvers(
        goal_id=cli.GOAL_ID, registry_path=registry, runtime_root=runtime,
        goal_ref=receipt.get("goal_ref"), selected_todo={"todo_id": cli.TODO_ID},
        settlement_identity=bound,
        require_effect_ref=partial(probes.require_settlement_effect_ref, settlement_identity=bound),
        append_settlement_event=append,
        finish_explore_delivery=lambda value: value, spend_confirmation_only=confirmation,
    )


def _receipt_attempt(monkeypatch, log, kind, fault, operation, *, before_debit=None):
    """Observe only syncs of the Turn receipt, after its line is visible."""
    original = os.fsync
    synced = []
    injected = False

    def observe(fd):
        nonlocal injected
        # A later quota receipt sync cannot justify a debit already published.
        if log.exists() and (before_debit is None or not cli._spend_run_count(before_debit)):
            stat = os.fstat(fd)
            for path in (log, log.parent):
                if os.path.samestat(stat, path.stat()) and _matching(log, kind):
                    if path == fault:
                        injected = True
                        raise OSError(errno.EIO, "receipt sync failed")
                    original(fd)
                    synced.append(path)
                    return
        original(fd)

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", observe)
        result = operation()
    assert injected == (fault is not None)
    return result, synced


def _matching(log, kind):
    return [
        row for row in map(json.loads, log.read_bytes().splitlines())
        if row["event_kind"] == kind and row.get("run_id") == cli.TURN_ID
        and (kind != "todo_complete" or row.get("status") == "terminal_no_followup")
    ]


@pytest.mark.skipif(os.name != "posix", reason="directory sync is POSIX-only")
@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("directory", [False, True])
def test_writeback_failure_holds_composed_spend(tmp_path, monkeypatch, provider, directory):
    project, runtime, registry = cli._write_fixture(tmp_path)
    cli._initialize_fixture_authority(project, runtime, provider=provider)
    assert _guard(project, runtime, registry)[0] == 0
    log = rollout_event_log_path(runtime, cli.GOAL_ID)
    index = log.parent / "runs" / "index.jsonl"
    fault = log.parent if directory else log
    refresh = partial(
        _refresh, project, runtime, registry,
        "--delivery-boundary", "in_flight_continuation", "--settle-turn",
    )
    attempts = []
    for failed, expected in ((True, 0), (True, 0), (False, 1), (True, 1), (False, 1)):
        (code, reply), synced = _receipt_attempt(
            monkeypatch, log, "refresh_state", fault if failed else None, refresh
        )
        ack = reply["ok"]
        rows = _matching(log, "refresh_state")
        debits = cli._spend_run_count(runtime)
        attempts.append(
            f"⟨{log in synced}, {log.parent in synced}, {ack}, {debits}, {len(rows)}⟩".lower()
        )
        assert ack is (not failed) and (code == 0) == ack
        assert debits == expected
        assert len(rows) == 1
        assert rows[0]["details"]["settlement_effect_id"] == reply["settlement_identity"]["effect_id"]
        if failed:
            assert reply["receipt_repair_required"]
            assert not reply.get("settlement_owed")
            assert not reply.get("settlement_result", {}).get("ok")
            assert not reply.get("settlement_progress")
        else:
            assert log in synced and log.parent in synced
            assert reply["settlement_progress"]["state"] == "settled"
        records = list(map(json.loads, index.read_bytes().splitlines()))
        assert len(records) == expected + 1
        if len(attempts) == 1:
            initial = records[0], rows[0]
        assert initial == (records[0], rows[0])
        if expected:
            paid = json.loads(Path(records[1]["json_path"]).read_bytes())["quota_event"]
            assert paid["effect_ref"] == reply["settlement_identity"]["effect_id"] + "#quota_spend"
            assert paid["slots"] == 1
    _check_attempts(attempts, writeback=True)


@pytest.mark.skipif(os.name != "posix", reason="directory sync is POSIX-only")
@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("directory", [False, True])
def test_separate_spend_confirms_writeback_before_debit(tmp_path, monkeypatch, provider, directory):
    project, runtime, registry = cli._write_fixture(tmp_path)
    cli._initialize_fixture_authority(project, runtime, provider=provider)
    assert _guard(project, runtime, registry)[0] == 0
    log = rollout_event_log_path(runtime, cli.GOAL_ID)
    index = log.parent / "runs" / "index.jsonl"
    fault = log.parent if directory else log
    attempts = []

    def attempt(operation, failed):
        (code, reply), synced = _receipt_attempt(
            monkeypatch, log, "refresh_state", fault if failed else None, operation,
            before_debit=runtime,
        )
        ack = reply["ok"]
        rows = _matching(log, "refresh_state")
        debits = cli._spend_run_count(runtime)
        attempts.append(
            f"⟨{log in synced}, {log.parent in synced}, {ack}, {debits}, {len(rows)}⟩".lower()
        )
        assert ack is (not failed) and (code == 0) == ack
        assert debits == len(_matching(log, "quota_spend")) == int(ack)
        assert len(rows) == 1
        assert rows[0]["details"]["settlement_effect_id"] == reply["settlement_identity"]["effect_id"]
        if failed:
            assert reply["receipt_repair_required"]
            if len(attempts) == 1:
                # Only the original business writeback was appended.
                assert reply["appended"] is True
                [writeback] = map(json.loads, index.read_bytes().splitlines())
                assert writeback["classification"] == "validated_progress"
            else:
                assert reply["appended"] is False
                assert not reply.get("settlement_progress") and not reply.get("settlement_owed")
        else:
            assert log in synced and log.parent in synced
        return reply["settlement_identity"]

    original = attempt(partial(
        _refresh, project, runtime, registry, "--delivery-boundary", "in_flight_continuation",
    ), True)
    retained = index.read_bytes(), log.read_bytes()
    spend = partial(
        cli._run_cli, registry, runtime, "quota", "spend-slot", "--goal-id", cli.GOAL_ID,
        "--agent-id", cli.AGENT_ID, "--todo-id", cli.TODO_ID, "--source", "heartbeat",
        "--slots", "1", cwd=project,
    )
    explicit = partial(spend, "--turn-instance-id", cli.TURN_ID)
    (code, _), synced = _receipt_attempt(monkeypatch, log, "refresh_state", None, explicit)
    assert code == 0 and not synced  # Read-only preview needs no durability acknowledgement.
    for command in (explicit, spend):
        assert attempt(partial(command, "--execute"), True) == original
        assert retained == (index.read_bytes(), log.read_bytes())
    assert attempt(partial(explicit, "--execute"), False) == original
    _check_attempts(attempts, writeback=True)
    paid = index.read_bytes(), log.read_bytes()
    code, replay = explicit("--execute", via_subprocess=True)
    assert code == 0 and replay["idempotent_replay"] and replay["settlement_identity"] == original
    assert paid == (index.read_bytes(), log.read_bytes())
    [receipt] = _matching(log, "quota_spend")
    assert receipt["details"]["settlement_effect_id"] == original["effect_id"]
    record = json.loads(paid[0].splitlines()[-1])
    event = json.loads(Path(record["json_path"]).read_bytes())["quota_event"]
    assert event["effect_ref"] == original["effect_id"] + "#quota_spend" and event["slots"] == 1


@pytest.mark.skipif(os.name != "posix", reason="directory sync is POSIX-only")
@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_terminal_sync_keeps_completion_and_single_charge(tmp_path, monkeypatch, provider):
    from test_declared_terminal_settlement_cli import _fixture

    project, _, runtime, registry, run, lease, marker, _, _ = _fixture(tmp_path, monkeypatch, provider)
    binding = ("--goal-id", cli.GOAL_ID, "--agent-id", cli.AGENT_ID, "--todo-id", cli.TODO_ID,
               "--turn-instance-id", cli.TURN_ID)
    assert run("quota", "should-run", "--codex-app", *binding,
               "--available-capability", "shell", "--available-capability", "filesystem_write")[0] == 0
    complete = ("todo", "complete", *binding, *lease, "--project", str(project),
                "--state-file", str(project / f".codex/goals/{cli.GOAL_ID}/ACTIVE_GOAL_STATE.md"),
                "--evidence", "Check passed.")
    code, completed = run(*complete)
    assert code == 0, completed.get("error")
    code, updated = run("refresh-state", *binding, "--classification", "declared_deliverable_complete",
                        "--delivery-batch-scale", "implementation", "--delivery-outcome", "outcome_progress",
                        "--vision-state", "vision_closed", "--vision-summary", "Declared check passed.",
                        "--vision-acceptance", "The original declared deliverable check passed.",
                        "--no-global-sync", "--suppress-external-sinks", "--settle-turn")
    assert code == 0, updated.get("error")
    log = rollout_event_log_path(runtime, cli.GOAL_ID)
    terminal = partial(run, *complete, "--no-follow-up")
    attempts = []
    for fault in (log, log.parent, None):
        (code, reply), synced = _receipt_attempt(monkeypatch, log, "todo_complete", fault, terminal)
        assert reply["ok"] is (fault is None) and reply["ok"] == (code == 0)
        debits = cli._spend_run_count(runtime)
        assert debits == 1
        assert marker.read_text() == "run\n"
        rows = _matching(log, "todo_complete")
        assert len(rows) == 1
        assert rows[0]["details"]["settlement_effect_id"] == completed["settlement_identity"]["effect_id"]
        attempts.append(
            f"⟨{log in synced}, {log.parent in synced}, {reply['ok']}, {debits}, {len(rows)}⟩".lower()
        )
        if fault:
            assert reply["receipt_repair_required"]
        else:
            assert log in synced and log.parent in synced
            assert reply["settlement_result"]["ok"]
            assert reply["idempotent_replay"]

    _check_attempts(attempts)


@pytest.mark.skipif(os.name != "posix", reason="directory sync is POSIX-only")
@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_run_once_rechecks_existing_receipts(tmp_path, monkeypatch, provider):
    from loopx.todos import complete_goal_todo

    project, runtime, registry = cli._write_fixture(tmp_path)
    cli._initialize_fixture_authority(project, runtime, provider=provider)
    assert _guard(project, runtime, registry)[0] == 0
    code, updated = _refresh(project, runtime, registry, "--delivery-boundary",
                             "in_flight_continuation", "--settle-turn")
    assert code == 0
    identity = updated["settlement_identity"]
    # run-once binds completion to the Turn instance, whereas the standalone
    # Todo CLI uses the opaque effect key. They cannot stand in for each other.
    completed = complete_goal_todo(
        registry_path=registry, runtime_root_arg=str(runtime), goal_id=cli.GOAL_ID,
        todo_id=cli.TODO_ID, agent_id=cli.AGENT_ID, evidence="Validated the original request.",
        no_followup=True, completion_turn_key=cli.TURN_ID, completion_identity_source="turn_settlement",
    )
    assert completed["ok"]
    log = rollout_event_log_path(runtime, cli.GOAL_ID)
    row, = _matching(log, "refresh_state")
    repair = _resolvers(registry, runtime, identity, row, repair=True)[3]
    response = repair(identity["effect_id"] + "#terminal_closeout")
    assert response["kind"] == "committed", response.get("reason")
    _, write, _, close = _resolvers(registry, runtime, identity, row)
    before = log.read_bytes()
    for resolve, kind, suffix in (
        (write, "refresh_state", "durable_writeback"),
        (close, "todo_complete", "terminal_closeout"),
    ):
        probe = partial(resolve, identity["effect_id"] + "#" + suffix)
        for fault in (log, log.parent, None):
            observed, synced = _receipt_attempt(monkeypatch, log, kind, fault, probe)
            assert observed["kind"] == ("unknown" if fault else "committed"), observed.get("reason")
            if not fault:
                assert log in synced and log.parent in synced
            assert log.read_bytes() == before


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_busy_writer_holds_first_debit_but_not_settled_readback(tmp_path, monkeypatch, provider):
    from contextlib import contextmanager
    from loopx import rollout_event_log

    project, runtime, registry = cli._write_fixture(tmp_path)
    cli._initialize_fixture_authority(project, runtime, provider=provider)
    assert _guard(project, runtime, registry)[0] == 0
    code, refresh = _refresh(project, runtime, registry)
    assert code == 0
    command = refresh["settlement_owed"]["command"]

    @contextmanager
    def busy(*args, **kwargs):
        raise TimeoutError("another Turn owns the writer")
        yield

    def contended():
        with monkeypatch.context() as patch:
            patch.setattr(rollout_event_log, "exclusive_cross_runtime_file_lock", busy)
            return _execute(command, project, runtime, registry)

    code, held = contended()
    assert code != 0 and held["receipt_repair_required"] and cli._spend_run_count(runtime) == 0
    assert _execute(command, project, runtime, registry)[0] == 0
    code, replay = contended()
    assert code == 0 and replay["idempotent_replay"] and cli._spend_run_count(runtime) == 1
