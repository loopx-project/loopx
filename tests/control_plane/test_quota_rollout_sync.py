"""A visible rollout receipt may still be awaiting durable acknowledgement."""

import errno
import json
import os
import subprocess
from functools import partial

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
        synced = []

        def observe(fd):
            stat = os.fstat(fd)
            target = next(
                (path for path in (log, log.parent) if os.path.samestat(stat, path.stat())),
                None,
            )
            if fault is not None and target == fault:
                raise OSError(errno.EIO, "receipt sync failed")
            original(fd)
            if target:
                synced.append(target)

        with monkeypatch.context() as patch:
            patch.setattr(os, "fsync", observe)
            result = operation()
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

    bound = probes.resolve_turn_settlement_identity(
        {"settlement_plan": {"identity": identity}}, goal_id=cli.GOAL_ID,
        agent_id=cli.AGENT_ID, selected_todo={"todo_id": cli.TODO_ID},
    )
    resolvers = []
    effect = bound.effect_id + "#quota_spend"

    def committed(result):
        return result["kind"] == "committed"

    for confirmation in (False, True):
        resolve = probes.build_turn_settlement_resolvers(
            goal_id=cli.GOAL_ID, registry_path=registry, runtime_root=runtime,
            goal_ref=receipt.get("goal_ref"), selected_todo={"todo_id": cli.TODO_ID},
            settlement_identity=bound,
            require_effect_ref=partial(probes.require_settlement_effect_ref, settlement_identity=bound),
            append_settlement_event=lambda *args, **kw: pytest.fail("unexpected repair"),
            finish_explore_delivery=lambda value: value, spend_confirmation_only=confirmation,
        )[2]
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
    if os.environ.get("LOOPX_TEST_NATIVE_LEAN") == "1":
        model = cli.REPO_ROOT / "regression" / "RolloutDurability.lean"
        subprocess.run(
            ["lean", "-DwarningAsError=true", "--stdin"],
            input=model.read_text(encoding="utf-8") + "\nopen RolloutSync\n"
            + f"example : [{', '.join(observations)}].all valid = true := by decide\n",
            text=True, check=True, timeout=90,
        )
