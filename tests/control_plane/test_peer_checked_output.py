"""An explicit peer citation survives readback without becoming a live verdict."""

import hashlib
import json
import sys

from test_goal_acceptance_cli import acceptance_goal as acceptance_goal


def test_peer_checked_output_tracks_only_the_selected_reply(acceptance_goal):
    project, document, cli, run = acceptance_goal
    registry = document.parent / "registry.json"
    source = json.loads(registry.read_text())
    source["goals"][0]["coordination"]["registered_agents"].append("reader")
    registry.write_text(json.dumps(source))
    goal = ("--goal-id", "goal-acceptance")

    def inbox(action, actor, *args, expected=0):
        code, data = run("manager-inbox", action, *goal, "--agent-id", actor, *args)
        assert code == expected, data
        return data

    brief = document.parent / "request.json"
    brief.write_text(json.dumps({
        "schema_version": "collaboration_brief_v0", "purpose": "Read the checked export",
        "context": "Keep the original order", "constraints": [], "inputs": [],
        "acceptance": ["Match the source"], "return_requirement": "Identify the exact output",
    }))
    request = inbox("request", "reader", "--peer-agent-id", "agent-a",
                    "--operation-id", "export", "--brief-file", str(brief))
    address = ("--request-id", request["request_id"])
    inbox("read", "agent-a", *address)
    inbox("acknowledge", "agent-a", *address, "--decision", "adopt", "--reason", "Compare files")
    message = (*address, "--reply-text", "Export available")
    inbox("report", "agent-a", *message)
    artifact = project / "artifact.txt"
    artifact.write_text("first edition")
    checker = project / "check.py"
    checker.write_text("from pathlib import Path\nassert Path('artifact.txt').read_text() == 'first edition'\n")
    contract = json.loads(document.read_text())
    contract["scope"] = {"kind": "selected_work", "todo_ids": ["todo_export"]}
    contract["criteria"][0].update(
        validation_argv=[sys.executable, "check.py"],
        validation_files=[{"path": "check.py", "sha256": hashlib.sha256(checker.read_bytes()).hexdigest()}],
        oracle={"kind": "owner_pinned_oracle", "source_id": "export-checker",
                "input_refs": [], "output_refs": ["artifact.txt"]},
    )
    document.write_text(json.dumps(contract))
    code, configured = cli("configure", "--document", str(document), "--execute",
                           "--expected-provider-revision", cli("inspect")[1]["provider_revision"])
    assert code == 0, configured
    code, completed = run("todo", "complete", *goal, "--todo-id", "todo_export",
                          "--agent-id", "agent-a", "--result-file", str(artifact))
    assert code == 0, completed
    operation = completed["original_receipt"]["operation_id"]
    digest = hashlib.sha256(b"first edition").hexdigest()
    claim = ("--checked-output", "todo_export", operation, "export", "artifact.txt", digest)
    update = (*message, "--update-id", "checked")
    inbox("report", "agent-a", *update, *claim, expected=1)  # no request link
    inbox("link", "agent-a", *address, "--related-todo-id", "todo_export")
    inbox("report", "agent-a", *message, *claim, expected=1)  # cannot retrofit
    mismatch = inbox("report", "agent-a", *update, *claim[:-1], "a" * 64, expected=1)
    assert "producer" in mismatch["error"] and digest not in mismatch["error"]
    inbox("report", "agent-a", *update, *claim)
    inbox("report", "agent-a", *update, expected=1)

    # Task history is a separate, local owner read. Never copy the entire reply.
    from types import SimpleNamespace
    from loopx.chat.todo_detail import _return_summary, _task_output_checks
    from loopx.capabilities.manager_context.tracking import query

    origin = SimpleNamespace(registry_path=registry, runtime_root=registry.parent / "runtime")

    def task_history():
        page = query(origin.runtime_root, registry, goal_ids=["goal-acceptance"],
                     owner_scope=True, related_todo_id="todo_export", include_checked_outputs=True)
        rows = [_return_summary(row) for row in page["rows"]]
        _task_output_checks(origin, "goal-acceptance", "todo_export", rows)
        assert len(rows) == 1
        earlier, checked = rows[0]["return_replies"]
        assert "checked_output" not in earlier
        assert checked["result_key"] == "conclusion-00000001"
        assert "Export available" not in json.dumps(rows)
        return checked["checked_output"]

    live = task_history()
    assert live == {"criterion_id": "export", "ref": "artifact.txt", "sha256": digest,
                    "checked_at": live["checked_at"], "state": "current"}
    artifact.write_text("second edition")
    assert task_history() == {**live, "state": "stale"}
    artifact.unlink()
    assert task_history() == {**live, "state": "unavailable"}
    artifact.write_text("first edition")
    assert task_history() == live
    artifact.write_text("second edition")
    inbox("report", "agent-a", *message, "--update-id", "later", *claim, expected=1)
    inbox("report", "agent-a", *update, *claim)  # retry the immutable observation
    first, later = inbox("read", "reader")["peer_returns"]["items"]
    assert "checked_output" not in first and later["result_key"] == "conclusion-00000001"
    citation = later["checked_output"]
    assert citation["todo_id"] == "todo_export" and citation["operation_id"] == operation
    assert citation["criterion_id"] == "export" and citation["ref"] == "artifact.txt"
    assert citation["sha256"] == digest and "first edition" not in json.dumps(later)
    row, = inbox("status", "agent-a", "--related-todo-id", "todo_export")["rows"]
    assert row["warnings"] == []
    assert all("checked_output" not in reply for reply in row["return_replies"])
    assert cli("inspect")[1]["goal_acceptance_contract"]["criteria"][0]["oracle"]["state"] == "stale"
