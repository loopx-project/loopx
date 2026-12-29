"""Race two real CLI replays at the receipt boundary after an indexed debit."""

import json
import os
import shlex
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest
from test_quota_authority_settlement_journey import (
    _guard,
    _refresh,
    cli,
    rollout_event_log_path,
)

from loopx.control_plane.goals.activation_service import set_goal_activation_state
from loopx.control_plane.projects.registry_codec import project_registry_transaction

_WORKER = """
import os, sys, time
from pathlib import Path
from loopx.cli_commands import quota
from loopx.entrypoint import main

phase, arrivals, worker = sys.argv[1:4]
original = quota.should_log_quota if phase == "retry" else quota._record_non_guard_quota_event

def record(*args, **kwargs):
    if phase == "before":
        os._exit(73)
    if phase == "after":
        original(*args, **kwargs)
        os._exit(73)
    decision = original(*args, **kwargs)
    directory = Path(arrivals)
    assert type(decision) is bool
    (directory / f"{worker}-{int(decision)}").touch()
    deadline = time.monotonic() + 20
    while len(list(directory.iterdir())) < 2:
        if time.monotonic() > deadline:
            raise TimeoutError("second replay did not reach receipt publication")
        time.sleep(0.01)
    return decision

if phase == "retry":
    quota.should_log_quota = record
else:
    quota._record_non_guard_quota_event = record
raise SystemExit(main(sys.argv[4:]))
"""


@pytest.fixture(scope="module")
def receipt_checks():
    checks = []
    yield checks
    if os.environ.get("LOOPX_TEST_NATIVE_LEAN") == "1":
        assert checks, "no synchronized receipt observations"
        model = (cli.REPO_ROOT / "regression/CrashRecovery.lean").read_text(
            encoding="utf-8"
        )
        subprocess.run(
            ["lean", "-DwarningAsError=true", "--stdin"],
            input=model + "\nopen CrashRecovery.ReceiptRace\n" + "\n".join(checks),
            text=True,
            check=True,
            timeout=90,
        )


def _reply(requested, result):
    fields = (
        requested,
        result["appended"],
        result.get("rollout_event", {}).get("appended", False),
    )
    assert all(type(value) is bool for value in fields)
    return "⟨" + ", ".join(map(json.dumps, fields)) + "⟩"


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("phase", ["after", "before"])
@pytest.mark.parametrize("resume", [False, True])
def test_spend_run_only_or_receipted_retry_publishes_once(
    tmp_path, provider, phase, resume, receipt_checks
):
    project, runtime, registry = cli._write_fixture(tmp_path)
    cli._initialize_fixture_authority(project, runtime, provider=provider)
    assert _guard(project, runtime, registry)[0] == 0
    code, refresh = _refresh(
        project, runtime, registry, "--delivery-boundary", "in_flight_continuation"
    )
    assert code == 0
    args = shlex.split(refresh["settlement_owed"]["command"])[1:]
    arrivals = tmp_path / "arrivals"
    arrivals.mkdir()
    log = rollout_event_log_path(runtime, cli.GOAL_ID)
    index = log.parent / "runs" / "index.jsonl"

    def invoke(stage, worker="original"):
        return subprocess.run(
            [
                sys.executable,
                "-c",
                _WORKER,
                stage,
                str(arrivals),
                worker,
                "--format",
                "json",
                *args,
            ],
            cwd=project,
            capture_output=True,
            timeout=60,
            env={
                **os.environ,
                "LOOPX_USAGE_PING": "0",
                "PYTHONPATH": str(cli.REPO_ROOT),
            },
        )

    def receipts():
        return [
            row
            for row in map(json.loads, log.read_bytes().splitlines())
            if row["event_kind"] == "quota_spend" and row.get("run_id") == cli.TURN_ID
        ]

    child = invoke(phase)
    assert child.returncode == 73, child.stderr[:400]
    assert cli._spend_run_count(runtime) == 1
    initial = receipts()
    assert len(initial) == int(phase == "after")
    code, winner = cli._run_cli(
        registry,
        runtime,
        "quota",
        "spend-slot",
        "--execute",
        "--source",
        "controller",
        "--goal-id",
        cli.GOAL_ID,
        "--agent-id",
        cli.AGENT_ID,
        cwd=project,
        via_subprocess=True,
    )
    assert code == 0 and winner["appended"]
    before = index.read_bytes()
    for state in ["stopped", "active"] if resume else ["stopped"]:
        assert set_goal_activation_state(
            registry_path=registry,
            runtime_root_override=str(runtime),
            goal_id=cli.GOAL_ID,
            state=state,
            actor_kind="owner",
            execute=True,
        )["written"]
    with project_registry_transaction(registry, operation="test_change_limit") as tx:
        payload = tx.payload_copy()
        payload["goals"][0]["quota"]["allowed_slots"] = 1
        assert tx.commit(payload)

    with ThreadPoolExecutor(max_workers=2) as pool:
        retries = list(pool.map(invoke, ["retry", "retry"], ["a", "b"]))
    assert all(p.returncode == 0 for p in retries), [p.stderr[:400] for p in retries]
    assert len(list(arrivals.iterdir())) == 2
    assert index.read_bytes() == before
    assert cli._spend_run_count(runtime) == 2
    final = receipts()
    assert len(final) == 1
    if initial:
        assert final == initial
    results = [json.loads(p.stdout) for p in retries]
    replies = []
    for worker, result in zip(("a", "b"), results, strict=True):
        [marker] = arrivals.glob(f"{worker}-*")
        requested = marker.name == f"{worker}-1"
        assert requested == (not initial)
        replies.append(_reply(requested, result))
    receipt_checks.append(
        f"#guard accepts {len(initial)} {len(final)} {replies[0]} {replies[1]}"
    )
    for result in results:
        assert result["ok"] and result["appended"] is False
        assert result["settlement_identity"] == refresh["settlement_identity"]
        if initial:
            assert "rollout_event" not in result
        else:
            assert result["rollout_event"]["event_id"] == final[0]["event_id"]
    if not initial:
        assert sum(r["rollout_event"]["appended"] for r in results) == 1
