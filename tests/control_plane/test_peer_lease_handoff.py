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
@pytest.mark.parametrize("mixed_links", [False, True], ids=["sole-handoff", "mixed-links"])
def test_peer_lease_takeover_preserves_work_and_fences_late_completion(
        tmp_path, monkeypatch, capsys, provider, mixed_links):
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
    def add_work(text, operation, *extra):
        return cli("todo", "add", *goal, "--role", "agent", "--text", text,
                   "--claimed-by", "original-worker", "--operation-id", operation, *extra)["todo_id"]

    def target(tid):
        return (*goal, "--todo-id", tid)

    def claim(tid, worker, operation, *, ok=True):
        return cli("todo", "claim", *target(tid), "--agent-id", worker,
                   "--claimed-by", worker, "--claim-operation-id", operation, ok=ok)

    def lease(tid):
        return cli("task-lease", "inspect", *target(tid))["lease"]

    def status(tid):
        return cli("todo", "list", *target(tid))["todo"]["status"]

    def complete(tid, worker, active_lease, *, ok=True):
        return cli("todo", "complete", *target(tid), "--agent-id", worker,
                   "--task-lease-idempotency-key", active_lease["idempotency_key"],
                   "--task-lease-expected-version", str(active_lease["version"]),
                   "--evidence", "peer-output-checked", "--no-follow-up", ok=ok)

    todo = add_work("Check the component totals", "peer-work",
                    "--validation-command-json", json.dumps(validator))
    claim(todo, "original-worker", "original-claim")
    original = lease(todo)
    expiring = [original]
    first_links = [todo]
    if mixed_links:
        retained = add_work("Check the explanatory notes", "retained-work")
        completed_elsewhere = add_work("Check the recorded input", "transferred-work")
        claim(completed_elsewhere, "original-worker", "second-original-claim")
        expiring.append(lease(completed_elsewhere))
        first_links.extend([retained, completed_elsewhere])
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

    def delegate(worker, operation, linked):
        rid = cli("manager-inbox", "request", *goal, "--agent-id", "requester",
                  "--peer-agent-id", worker, "--operation-id", operation,
                  "--brief-file", str(brief_file))["request_id"]
        subject = (*goal, "--agent-id", worker, "--request-id", rid)
        cli("manager-inbox", "acknowledge", *subject, "--decision", "adopt", "--reason", "Check the original input")
        ids = [argument for tid in linked for argument in ("--related-todo-id", tid)]
        assert set(cli("manager-inbox", "link", *subject, *ids)["todo_ids"]) == set(linked)
        return rid

    first = delegate("original-worker", "original-assignment", first_links)
    claim(todo, "replacement-worker", "replacement-claim", ok=False)
    expired = max(datetime.fromisoformat(item["expires_at"].replace("Z", "+00:00"))
                  for item in expiring) + timedelta(seconds=2)

    class AfterExpiry(datetime):
        @classmethod
        def now(cls, tz=None):
            return expired.astimezone(tz) if tz else expired.astimezone().replace(tzinfo=None)

    # Use the production claim clock seam, without changing persisted lease bytes.
    monkeypatch.setattr(runtime_time, "datetime", AfterExpiry)
    claim(todo, "replacement-worker", "replacement-claim")
    replacement = lease(todo)
    if mixed_links:
        claim(completed_elsewhere, "replacement-worker", "second-replacement-claim")
        complete(completed_elsewhere, "replacement-worker", lease(completed_elsewhere))
        assert status(completed_elsewhere) == "done"
    assert replacement["owner"] == "replacement-worker"
    assert replacement["lease_epoch"] > original["lease_epoch"]
    assert replacement["version"] > original["version"]

    second = delegate("replacement-worker", "continued-assignment", [todo])
    assert second != first
    # A changed input still takes precedence over routing advice.
    previous = source.read_bytes()
    source.write_text('{"total": 6}', encoding="utf-8")
    changed, = cli("manager-inbox", "read", *goal, "--agent-id", "original-worker")["items"]
    assert changed["receiver_followthrough"]["step"] == "recover_evidence"
    assert "child request" not in changed["next_action"]
    source.write_bytes(previous)
    stale_page = cli("manager-inbox", "read", *goal, "--agent-id", "original-worker")
    stale_request = next(item for item in stale_page["items"] if item["request_id"] == first)
    recovery = stale_request["receiver_followthrough"]
    assert recovery["recorded_decision"] == "adopt"
    assert recovery["step"] == "review_request_work" and recovery["answer_owed"]
    links = {item["todo_id"]: item for item in recovery["linked_todos"]}
    assert links[todo]["handoff_confirmed"] is True and links[todo]["status"] == "open"
    assert "title" not in links[todo] and "replacement-worker" not in json.dumps(recovery)
    advice = recovery["next_action"]
    assert advice == stale_request["next_action"]
    assert "child request" in advice and "direct requester" in advice
    assert "checked output" in advice and "producer" in advice
    assert "original-worker" not in advice
    if mixed_links:
        assert links[completed_elsewhere]["handoff_confirmed"] is True
        assert links[completed_elsewhere]["status"] == "done" and "title" not in links[completed_elsewhere]
        assert links[retained]["status"] == "open" and not links[retained].get("handoff_confirmed")
        assert "remaining_work" in stale_request["next_action"]
    else:
        assert "report the handoff to the original requester" in stale_request["next_action"]

    output.write_text('{"values": [2, 3]}', encoding="utf-8")
    complete(todo, "original-worker", original, ok=False)
    assert status(todo) == "open" and lease(todo) == replacement
    handoff_note = "The linked work changed owners and is still open."

    # A transferred task does not transfer the original receiver's inbox.
    def refused(request_id):
        return cli("manager-inbox", "report", *goal, "--agent-id", "replacement-worker",
                   "--request-id", request_id, "--reply-text", "Wrong request", ok=False)

    denied = refused(first)
    assert denied == refused("0" * 64)
    assert not denied["ok"] and "inbox" in denied["error"] and "request ID" in denied["error"]
    assert all(secret not in json.dumps(denied) for secret in
               (first, "original-worker", "manager-context", "entries", tmp_path.name))
    assert refused("invalid")["error"] == "invalid context request id"
    assert lease(todo) == replacement
    report_original = ("manager-inbox", "report", *goal, "--agent-id", "original-worker", "--request-id", first)
    if mixed_links:
        cli(*report_original, "--reply-text", handoff_note,
            "--remaining-work", "Verify the explanatory notes", "--resume-when", "Notes are checked")
        still_open, = cli("manager-inbox", "read", *goal, "--agent-id", "original-worker")["items"]
        assert still_open["request_id"] == first
        assert still_open["receiver_followthrough"]["answer_owed"]
        assert still_open["remaining_work"]["summary"] == "Verify the explanatory notes"
        assert status(retained) == "open"

        claim(retained, "original-worker", "retained-validation")
        complete(retained, "original-worker", lease(retained))
        cli(*report_original, "--reply-text", "The explanatory notes were verified.", "--update-id", "verified-retained")
        finished, = cli("manager-inbox", "read", *goal, "--agent-id", "original-worker",
                        "--request-id", first)["items"]
        assert finished["inbox_state"] == "settled"
        assert not finished["receiver_followthrough"]["answer_owed"]
        assert "next_action" not in finished["receiver_followthrough"]
    else:
        cli(*report_original, "--reply-text", handoff_note)
    assert status(todo) == "open"

    output.write_text('{"values": [2, 99]}', encoding="utf-8")
    complete(todo, "replacement-worker", replacement, ok=False)
    assert status(todo) == "open"
    output.write_text('{"values": [2, 3]}', encoding="utf-8")
    complete(todo, "replacement-worker", replacement)
    assert status(todo) == "done"

    result_digest = hashlib.sha256(output.read_bytes()).hexdigest()
    cli("manager-inbox", "report", *goal, "--agent-id", "replacement-worker",
        "--request-id", second, "--reply-text", result_digest)
    returned = cli("manager-inbox", "read", *goal, "--agent-id", "requester")["peer_returns"]["items"]
    expected = {(first, "original-worker", handoff_note),
                (second, "replacement-worker", hashlib.sha256(output.read_bytes()).hexdigest())}
    if mixed_links:
        expected.add((first, "original-worker", "The explanatory notes were verified."))
    assert {(row["request_id"], row["agent_id"], row["text"]) for row in returned} == expected

    # The requester independently checks both the bytes and the original acceptance.
    assert sum(json.loads(output.read_text())["values"]) == json.loads(source.read_text())["total"]
    turn = "requester-artifact-review"
    offered = read_inbox(runtime, registry, "goal-a", "requester", turn_instance_id=turn)["peer_returns"]["items"]
    assert {item["request_id"] for item in offered} == {first, second}
    for row in offered:
        cli("manager-inbox", "acknowledge-return", *goal, "--agent-id", "requester",
            "--request-id", row["request_id"], "--result-key", row.get("result_key", "conclusion"),
            "--turn-instance-id", turn, "--disposition", "accepted")
    assert not cli("manager-inbox", "read", *goal, "--agent-id", "requester").get("peer_returns", {}).get("items")
