"""An abandoned delegation worker can leave its independently fenced native Turn alive."""
from __future__ import annotations

import errno
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from loopx.capabilities.manager_context.roundtrip import drain
from loopx.file_lock import LOCK_HOLDER_RELEASED, lock_holder_liveness
from test_delegation_request_subject import ordinary_source  # noqa: F401 -- prepared Chat request
from test_local_delegation import service as delegation_service, until  # noqa: F401 -- real File/SQLite fixture

# A row for every invocation, even if two processes receive the same request simultaneously.
HOST_COUNTER = """
import sqlite3
work = next(s['content'] for s in request['work_contract']['interaction_contract']['agent_channel']['work_context']['sources'] if s.get('source') == 'delegation_work')
with sqlite3.connect(root / 'receiver.sqlite') as receiver:
    receiver.execute('INSERT INTO starts VALUES (?,?,?,?)', (work['source_request']['request_id'],
        work['request_id'], work['turn_instance_id'], os.getpid()))
"""


def setup_receiver(root: Path) -> None:
    with sqlite3.connect(root / "receiver.sqlite") as db:
        db.execute("CREATE TABLE starts (source_id, peer_id, turn_instance_id, pid)")
        db.execute("CREATE TABLE returns (source_id, session_id, client_turn_id)")
    host = root / "fixture-host.py"
    marker = "counter = workspace / 'host-invocations'"
    original = host.read_text(encoding="utf-8")
    assert original.count(marker) == 1
    # Consume the compatibility input only after the competing worker has exited.
    read = "delegation = next("
    assert original.count(read) == 1
    delayed = "assert json.loads((workspace / 'DELEGATION.json').read_text())['request_id'] == work['request_id']"
    host.write_text(original.replace(marker, HOST_COUNTER + "\n" + marker)
                    .replace(read, delayed + "\n" + read), encoding="utf-8")


def observation(worker, operation, workspace: Path) -> dict:
    row = json.loads(worker.path(operation).read_bytes())
    return {
        "status": row["status"],
        "turn_key": row.get("turn_key"),
        "turn_instance_id": row.get("turn_instance_id"),
        "error": row.get("error"),
        "bootstrap_present": (workspace / "DELEGATION.json").exists(),
    }


@pytest.mark.parametrize("schedule", ["overlap", "lost-worker", "missing-journal", "write-failure"])
def test_competing_recipients_preserve_the_original_turn(ordinary_source, schedule, monkeypatch):  # noqa: F811
    if os.name != "posix" and schedule != "overlap":
        pytest.skip("this cut terminates only the outer POSIX worker while the nested native CLI survives")
    root, worker, binding, (store, session, turn, _, receipt, _), operation = ordinary_source
    setup_receiver(root)
    workspace = Path(binding["workspace"])
    args = [sys.executable, "-m", "loopx.collaboration_mcp", "--delegation-action", "worker",
            "--runtime-root", str(worker.root), "--registry", str(worker.registry), "--goal-id", worker.goal_id,
            "--agent-id", worker.agent_id, "--execution-config", str(worker.config), "--operation-id", operation]
    (root / "hold").touch()
    with subprocess.Popen(args, stdout=subprocess.DEVNULL) as first:
        try:
            assert until(lambda: (root / "host-started").exists() or first.poll() is not None)
            assert first.poll() is None and (root / "host-started").is_file()
            before = observation(worker, operation, workspace)
            journal, = (worker.root / "goals" / worker.goal_id / "turns").glob("*.json")
            original_key = json.loads(journal.read_bytes())["turn_key"]
            if schedule != "overlap":
                first.kill()
                first.wait(timeout=15)
            # The native host stays blocked until the second process has completed its attempt.
            if schedule == "write-failure":
                write = worker._fenced_write

                def fail_observation(path, row):
                    if row["status"] == "running" and row.get("turn_key") == original_key:
                        raise OSError(errno.EIO, "injected observation failure")
                    write(path, row)

                with monkeypatch.context() as fault:
                    fault.setattr(worker, "_fenced_write", fail_observation)
                    with pytest.raises(OSError, match="injected observation failure"):
                        worker.execute(operation)
            else:
                subprocess.run(args, check=True, timeout=45)
            during = observation(worker, operation, workspace)
            assert during["status"] == "running" and during["bootstrap_present"], during
        finally:
            (root / "release").touch()
            try:
                first.wait(timeout=65)
            except subprocess.TimeoutExpired:
                first.kill()
                first.wait()
                raise

    # A surviving native CLI owns its own journal and settlement. Wait for its
    # clean release before removing evidence or offering the same operation again.
    assert until(lambda: json.loads(journal.read_bytes())["status"] == "committed"
                 and lock_holder_liveness(journal)[0] == LOCK_HOLDER_RELEASED, timeout=65)
    missing = None
    if schedule == "missing-journal":
        backup = journal.rename(root / "held-journal.json")
        try:
            subprocess.run(args, check=True, timeout=45)
            missing = observation(worker, operation, workspace)
        finally:
            backup.rename(journal)
    resume = [sys.executable, "-m", "loopx.cli", "--format", "json",
              "--registry", str(worker.registry), "--runtime-root", str(worker.root),
              "delegation", "resume", "--goal-id", worker.goal_id, "--agent-id", worker.agent_id,
              "--execution-config", str(worker.config), "--operation-id", operation, "--execute"]
    resumed = subprocess.run(resume, check=True, capture_output=True, timeout=60)
    assert json.loads(resumed.stdout)["operation_id"] == operation
    assert until(lambda: observation(worker, operation, workspace)["status"] in {"accepted", "rejected"})
    subprocess.run(args, check=True, timeout=45)  # Delayed duplicate after completion.
    final = observation(worker, operation, workspace)
    identity = json.loads(worker.path(operation).read_bytes())["identity"]

    store.update_turn(session["session_id"], turn["turn_id"], status="completing",
                      response={"context_handoff_receipt": receipt})
    store.finalize_managed_turn_completion(session["session_id"], turn["turn_id"])

    def return_transport(route, *_args, **_kwargs):
        with sqlite3.connect(root / "receiver.sqlite") as db:
            db.execute("INSERT INTO returns VALUES (?,?,?)",
                       (route["request_id"], route["session_id"], route["client_turn_id"]))
        return {"message_id": "original-fixture-return", "reply_verified": True}

    for _ in range(2):
        drain(worker.root, worker.registry, store, return_transport)
    evidence = {"schedule": schedule, "operation": operation, "source": receipt["request_id"],
                "peer": identity["request_id"], "session": session["session_id"], "goal": worker.goal_id,
                "client_turn": turn["client_turn_id"], "original_key": original_key,
                "before": before, "during": during, "missing": missing, "final": final}
    (root / "claim-observations.json").write_text(json.dumps(evidence), encoding="utf-8")
    with sqlite3.connect(root / "receiver.sqlite") as db:
        assert db.execute("SELECT source_id, peer_id, turn_instance_id FROM starts").fetchall() == [
            (receipt["request_id"], identity["request_id"], before["turn_instance_id"])]
        assert db.execute("SELECT * FROM returns").fetchall() == [
            (receipt["request_id"], session["session_id"], turn["client_turn_id"])]
    if schedule == "write-failure":
        assert during["turn_key"] == before["turn_key"]  # The observation did not reach disk.
    elif schedule != "overlap":
        assert during["turn_key"] == original_key
    if missing:
        assert missing["status"] == "running" and missing["turn_key"] == original_key
        assert "journal" in missing["error"]
    assert final["status"] == "accepted" and final["turn_key"] == original_key, final
    assert not final["bootstrap_present"]
    runs = journal.parent.parent / "runs/index.jsonl"
    business = [json.loads(line) for line in runs.read_text().splitlines()]
    assert [r["classification"] for r in business] == ["artifact_written", "quota_slot_spent"]
    assert all(r["settlement_identity"]["request_subject"]["request_id"] == receipt["request_id"] for r in business)
    assert json.loads(Path(business[1]["json_path"]).read_bytes())["quota_event"]["slots"] == 1
