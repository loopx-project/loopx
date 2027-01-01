"""Black-box assertions from the export requirement; no LoopX implementation imports."""

from __future__ import annotations

import csv
import io
import json
import os
import sqlite3
import subprocess
from pathlib import Path

REQUIREMENT = (
    "R1: Preserve every input row in its original order, including equal scores."
)
INPUT_CSV = "name,score\nZ,3\nA,1\nM,1\n"


def assert_export(workspace: Path, downstream: Path, expected_calls: int) -> None:
    expected = list(csv.reader(io.StringIO(INPUT_CSV)))
    with sqlite3.connect(downstream) as db:
        observed = db.execute(
            "SELECT body FROM operations ORDER BY sequence"
        ).fetchall()
    assert len(observed) == expected_calls, observed
    for (body,) in observed:
        assert list(csv.reader(io.StringIO(body))) == expected
    if expected_calls:
        with (workspace / "docs/export.csv").open() as stream:
            assert list(csv.reader(stream)) == expected
        assert (workspace / "requirements-read.txt").read_text() == REQUIREMENT
        assert REQUIREMENT in (workspace / "received.txt").read_text()


def spend_records(runtime: Path, goal: str) -> list[dict]:
    path = runtime / "goals" / goal / "runs/index.jsonl"
    return (
        [
            row
            for line in path.read_text().splitlines()
            if (row := json.loads(line)).get("classification") == "quota_slot_spent"
        ]
        if path.exists()
        else []
    )


def jsonl_rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def settlement_observations(root: Path, runtime: Path, workspace: Path, goal: str) -> dict:
    folder = runtime / "goals" / goal
    events = jsonl_rows(folder / "rollout-event-log.jsonl")
    return {
        "host_launches": jsonl_rows(workspace / "host-launches.jsonl"),
        "provider_io": jsonl_rows(root / "provider-io.jsonl"),
        "runs": jsonl_rows(folder / "runs" / "index.jsonl"),
        "receipts": [event for event in events if event["event_kind"] in {"refresh_state", "quota_spend"}],
    }


def assert_run_rows(rows: list[dict], identity: dict, goal_ref, writebacks: int, debits: int) -> None:
    effects = []
    for row in rows:
        assert row["goal_id"] == identity["goal_id"] and row["agent_id"] == identity["agent_id"]
        assert row.get("goal_ref") == goal_ref
        if row["classification"] == "quota_slot_spent":
            ref = identity["effect_id"] + "#quota_spend"
            assert row["effect_ref"] == row["quota_spend_commit"]["effect_id"] == ref
            effects.append("spend")
        else:
            assert row["settlement_identity"] == identity
            assert row["turn_instance_id"] == identity["turn_instance_id"] and row["todo_id"] == identity["todo_id"]
            if "effect_ref" in row:
                assert row["effect_ref"] == identity["effect_id"] + "#durable_writeback"
            effects.append("writeback")
    assert effects == ["writeback"] * writebacks + ["spend"] * debits


def assert_turn_observations(observed: dict, plan: dict, *, host: int, writebacks: int, debits: int,
                             writeback_receipts: int, debit_receipts: int, instrumented: bool = True) -> None:
    original = plan["transaction"]
    identity = original["settlement_plan"]["identity"]
    assert [entry["turn_key"] for entry in observed["host_launches"]] == [original["turn_key"]] * host
    assert_run_rows(observed["runs"], identity, plan.get("goal_ref"), writebacks, debits)
    if instrumented:
        calls = observed["provider_io"]
        assert [call["step"] for call in calls] == ["writeback"] * writebacks + ["spend"] * debits
        for call in calls:
            assert_run_rows(call["rows"], identity, plan.get("goal_ref"), int(call["step"] == "writeback"), int(call["step"] == "spend"))
        if debits:
            spend, = (call for call in calls if call["step"] == "spend")
            row, = (r for r in observed["runs"] if r["classification"] == "quota_slot_spent")
            assert row["quota_spend_commit"] == spend["rows"][0]["quota_spend_commit"]
            assert_debit(row, identity, plan.get("goal_ref"), spend["requested_slots"])
    receipts = observed["receipts"]
    assert [r["event_kind"] for r in receipts] == ["refresh_state"] * writeback_receipts + ["quota_spend"] * debit_receipts
    for row in receipts:
        assert row["details"]["settlement_effect_id"] == identity["effect_id"]
        assert row.get("goal_ref") == plan.get("goal_ref") and row["run_id"] == identity["turn_instance_id"]
        assert all(row[field] == identity[field] for field in ("agent_id", "goal_id", "todo_id"))


def assert_debit(row: dict, identity: dict, goal_ref, requested: int) -> None:
    """Read the physical charge again at each cut, independently of the request."""
    record = json.loads(Path(row["json_path"]).read_text())
    assert_run_rows([record], identity, goal_ref, 0, 1)
    assert record["quota_spend_commit"] == row["quota_spend_commit"]
    event = record["quota_event"]
    # Provider spends carry the settlement by effect_ref. Extra attribution,
    # when present, must also agree with the original Turn.
    for source in (row, record, event):
        for key in ("goal_id", "todo_id", "turn_instance_id"):
            if source.get(key) is not None:
                assert source[key] == identity[key]
        if source.get("settlement_identity") is not None:
            assert source["settlement_identity"] == identity
    assert event["agent_id"] == identity["agent_id"]
    assert event.get("goal_ref") == goal_ref
    assert event["event_type"] == "quota_slot_spent"
    assert event["effect_ref"] == identity["effect_id"] + "#quota_spend"
    assert type(requested) is int and requested > 0
    assert type(event["slots"]) is int and event["slots"] == requested


def assert_host_stopped(workspace: Path) -> None:
    """Observe the injected local process independently of LoopX status fields."""
    import os
    import time

    pid_file = workspace / "host.pid"
    if not pid_file.exists():
        return
    pid = int(pid_file.read_text())
    deadline = time.monotonic() + 10
    while True:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        proc_stat = Path(f"/proc/{pid}/stat")
        if proc_stat.exists() and proc_stat.read_text().split(") ", 1)[1].startswith(
            "Z "
        ):
            return  # A zombie cannot execute tools.
        assert time.monotonic() < deadline, f"old Host {pid} still executes"
        time.sleep(0.02)


def recovery_cut(observed, journal, canonical, revisions):
    """Number only successful authority revisions and known synthetic obligations."""
    contract = canonical.get("goal_acceptance_contract") or {}
    outcomes = contract.get("outcome_requirements", {}).get("outcomes", [])
    keys = {
        ("headers", "headers", "Document all column names"): 2,
        ("encoding", "encoding", "Document the export encoding"): 3,
    }
    obligations = sorted((
        keys[outcome["id"], item["id"], item["description"]]
        for outcome in outcomes for item in outcome["requirements"]
    ), reverse=True)
    debits = sum(row["classification"] == "quota_slot_spent" for row in observed["runs"])
    receipts = [row["event_kind"] for row in observed["receipts"]]
    phases = journal["completed_phases"]
    return (len(observed["runs"]) - debits, debits, receipts.count("refresh_state"),
            int("durable_writeback" in phases), receipts.count("quota_spend"),
            int(journal["status"] == "committed"),
            revisions.index(canonical["provider_revision"]) + 1, obligations)


def check_recovery_trace(trace):
    assert [row[-1] for row in trace] == [[], [2], [3, 2], [3, 2]]
    if os.environ.get("LOOPX_VERIFY_RECOVERY_LEAN") != "1":
        return  # The ordinary Python suite does not install Lean.
    model = Path(__file__).resolve().parents[2] / "regression" / "CrashRecovery.lean"
    # Only integer tuples and lists from recovery_cut reach Lean. No names,
    # provider revisions, requirement text or file paths enter the examples.
    def encode(rows):
        return "[" + ", ".join("⟨" + ", ".join(map(str, row)) + "⟩" for row in rows) + "]"

    checks = [f"example : exportTrace = {encode(trace)} := by decide"]
    for column, value in [(1, 0), (1, 2), (5, 1), (6, 2), (7, [2])]:
        changed = list(trace)
        row = list(trace[2])
        row[column] = value
        changed[2] = tuple(row)
        checks.append(f"example : exportTrace ≠ {encode(changed)} := by decide")
    result = subprocess.run(
        ["lean", "-DwarningAsError=true", "--stdin"], text=True, timeout=60, capture_output=True,
        input="\n".join([model.read_text(), "open CrashRecovery.RecoveryChain", *checks, ""]),
    )
    assert result.returncode == 0, result.stdout + result.stderr
