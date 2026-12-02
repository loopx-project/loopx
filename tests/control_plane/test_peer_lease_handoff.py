"""Exercise peer mailbox, canonical claim and acceptance across one takeover."""
from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime, timedelta

import pytest

from loopx.cli import main as cli_main
from loopx.control_plane.collaboration.peers import read_inbox
from loopx.control_plane.runtime import time as runtime_time
from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime, promoted_create_fixture


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_peer_lease_takeover_preserves_work_and_fences_late_completion(tmp_path, monkeypatch, capsys, provider):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    registry, runtime, _ = promoted_create_fixture(
        tmp_path, provider=provider, handoff_mode="hard_lease",
        registered_agents=["requester", "original-worker", "replacement-worker"],
    )
    project = tmp_path / "project"
    monkeypatch.chdir(project)
    goal = ("--goal-id", "goal-a")

    def cli(*args, ok=True):
        status = cli_main(["--registry", str(registry), "--runtime-root", str(runtime),
                           "--format", "json", *args])
        payload = json.loads(capsys.readouterr().out)
        assert status == (0 if ok else 1), payload
        return payload

    source = project / "requirements.json"
    source.write_text('{"total": 5}', encoding="utf-8")
    output = project / "result.json"
    validator = [
        sys.executable, "-c",
        "import json; from pathlib import Path; "
        "expected=json.loads(Path('requirements.json').read_text())['total']; "
        "assert sum(json.loads(Path('result.json').read_text())['values']) == expected",
    ]
    todo = cli("todo", "add", *goal, "--role", "agent", "--text", "Check the component totals",
               "--claimed-by", "original-worker", "--operation-id", "peer-work",
               "--validation-command-json", json.dumps(validator))["todo_id"]
    target = (*goal, "--todo-id", todo)

    cli("todo", "claim", *target, "--agent-id", "original-worker",
        "--claimed-by", "original-worker", "--claim-operation-id", "original-claim")
    original = cli("task-lease", "inspect", *target)["lease"]
    brief = {
        "schema_version": "collaboration_brief_v0",
        "purpose": "Verify component totals", "context": "Use the retained source",
        "constraints": [], "inputs": [{"ref": source.name, "description": "Target total",
                                      "sha256": hashlib.sha256(source.read_bytes()).hexdigest()}],
        "acceptance": ["The component values sum to the source total"],
        "return_requirement": "Return the digest of the checked result",
    }
    brief_file = project / "brief.json"
    brief_file.write_text(json.dumps(brief), encoding="utf-8")

    def delegate(worker, operation):
        rid = cli("manager-inbox", "request", *goal, "--agent-id", "requester",
                  "--peer-agent-id", worker, "--operation-id", operation,
                  "--brief-file", str(brief_file))["request_id"]
        subject = (*goal, "--agent-id", worker, "--request-id", rid)
        cli("manager-inbox", "acknowledge", *subject, "--decision", "adopt", "--reason", "Check the original input")
        assert cli("manager-inbox", "link", *subject, "--related-todo-id", todo)["todo_ids"] == [todo]
        return rid

    first = delegate("original-worker", "original-assignment")
    successor_claim = ("todo", "claim", *target, "--agent-id", "replacement-worker",
                       "--claimed-by", "replacement-worker", "--claim-operation-id", "replacement-claim")
    cli(*successor_claim, ok=False)
    expired = datetime.fromisoformat(original["expires_at"].replace("Z", "+00:00")) + timedelta(seconds=2)

    class AfterExpiry(datetime):
        @classmethod
        def now(cls, tz=None):
            return expired.astimezone(tz) if tz else expired.astimezone().replace(tzinfo=None)

    # Use the production claim clock seam, without changing persisted lease bytes.
    monkeypatch.setattr(runtime_time, "datetime", AfterExpiry)
    cli(*successor_claim)
    replacement = cli("task-lease", "inspect", *target)["lease"]
    assert replacement["owner"] == "replacement-worker"
    assert replacement["lease_epoch"] > original["lease_epoch"]
    assert replacement["version"] > original["version"]

    second = delegate("replacement-worker", "continued-assignment")
    assert second != first
    stale_page = cli("manager-inbox", "read", *goal, "--agent-id", "original-worker")
    stale_request = next(item for item in stale_page["items"] if item["request_id"] == first)
    recovery = stale_request["receiver_followthrough"]
    assert recovery["recorded_decision"] == "adopt"
    assert recovery["step"] == "recover_evidence" and recovery["linked_todos"][0]["status"] == "unknown"
    assert "report the handoff to the original requester" in stale_request["next_action"]
    assert "replacement-worker" not in json.dumps(recovery)

    def complete(worker, lease, ok):
        return cli("todo", "complete", *target, "--agent-id", worker,
                   "--task-lease-idempotency-key", lease["idempotency_key"],
                   "--task-lease-expected-version", str(lease["version"]),
                   "--evidence", "peer-output-checked", "--no-follow-up", ok=ok)

    output.write_text('{"values": [2, 3]}', encoding="utf-8")
    complete("original-worker", original, False)
    assert cli("todo", "list", *target)["todo"]["status"] == "open"
    assert cli("task-lease", "inspect", *target)["lease"] == replacement
    handoff_note = "The linked work changed owners and is still open."
    cli("manager-inbox", "report", *goal, "--agent-id", "replacement-worker",
        "--request-id", first, "--reply-text", "Cannot report through the original worker", ok=False)
    cli("manager-inbox", "report", *goal, "--agent-id", "original-worker",
        "--request-id", first, "--reply-text", handoff_note)
    assert cli("todo", "list", *target)["todo"]["status"] == "open"

    output.write_text('{"values": [2, 99]}', encoding="utf-8")
    complete("replacement-worker", replacement, False)
    assert cli("todo", "list", *target)["todo"]["status"] == "open"
    output.write_text('{"values": [2, 3]}', encoding="utf-8")
    complete("replacement-worker", replacement, True)
    assert cli("todo", "list", *target)["todo"]["status"] == "done"

    result_digest = hashlib.sha256(output.read_bytes()).hexdigest()
    cli("manager-inbox", "report", *goal, "--agent-id", "replacement-worker",
        "--request-id", second, "--reply-text", result_digest)
    returned = cli("manager-inbox", "read", *goal, "--agent-id", "requester")["peer_returns"]["items"]
    assert {(row["request_id"], row["agent_id"], row["text"]) for row in returned} == {
        (first, "original-worker", handoff_note),
        (second, "replacement-worker", hashlib.sha256(output.read_bytes()).hexdigest()),
    }

    # The requester independently checks both the bytes and the original acceptance.
    assert sum(json.loads(output.read_text())["values"]) == json.loads(source.read_text())["total"]
    turn = "requester-artifact-review"
    offered = read_inbox(runtime, registry, "goal-a", "requester", turn_instance_id=turn)["peer_returns"]["items"]
    assert {item["request_id"] for item in offered} == {first, second}
    for rid in (first, second):
        cli("manager-inbox", "acknowledge-return", *goal, "--agent-id", "requester", "--request-id", rid,
            "--turn-instance-id", turn, "--disposition", "accepted")
    assert not cli("manager-inbox", "read", *goal, "--agent-id", "requester").get("peer_returns", {}).get("items")
