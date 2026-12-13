"""Real Goal, Inbox receipts and native Chat with only the Codex transport simulated."""
import hashlib
import json
import shlex
import subprocess

import pytest

from loopx.capabilities.native_chat import managed_inbox_read as inbox
from loopx.control_plane.collaboration.peers import request
from test_native_steward_private import finish, steward as steward_fixture
from test_native_steward_turn_host import cli, managed_fixture

steward = steward_fixture


def _deliver(runtime, actor, *, allow_workspace=False):
    registry = json.loads(runtime.registry_path.read_text())
    goal = next(row for row in registry["goals"] if row["id"] == actor["goal_id"])
    goal["coordination"]["registered_agents"].append("peer")
    if allow_workspace:
        goal["coordination"]["write_scope"] = ["**"]
    runtime.registry_path.write_text(json.dumps(registry))
    return request(runtime.coordination_runtime_root, runtime.registry_path, actor["goal_id"], "peer",
                   actor["agent_id"], "review-request", {
                       "schema_version": "collaboration_brief_v0", "purpose": "Check the retained artifact",
                       "context": "Compare both readings against the independent receipt",
                       "constraints": [], "inputs": [], "acceptance": ["Return actual findings"],
                       "return_requirement": "Return to the original requester",
                   })


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("replan", [True, False])
def test_required_read_reaches_the_worker_without_writable_control_state(steward, tmp_path, monkeypatch, provider, replan):
    from loopx.configure_goal import configure_goal

    service, session, actor, todo, _, capture = managed_fixture(steward, tmp_path, monkeypatch, provider)
    _, runtime, *_ = steward
    sid, goal, agent = session["session_id"], actor["goal_id"], actor["agent_id"]
    if replan:
        assert configure_goal(registry_path=runtime.registry_path, goal_id=goal,
                              execution_replan_after_turns=1, execute=True)["ok"]
        first, _ = service.submit(sid, agent_id=agent, operation_id="advance", todo_id=todo)
        assert finish(runtime, first)["response"]["native_loopx"]["status"] == "committed"
        cli(runtime, "todo", "add", "--goal-id", goal, "--role", "agent", "--text", "Check the next artifact",
            "--action-kind", "validate", "--claimed-by", agent, "--execute")
    incoming = _deliver(runtime, actor, allow_workspace=True)
    before = capture.stat().st_size
    turn, _ = service.submit(sid, agent_id=agent, operation_id="check-inbox", todo_id=None if replan else todo)
    result = finish(runtime, turn)
    assert result["status"] == "completed", result.get("error")
    calls = [json.loads(line) for line in capture.read_bytes()[before:].splitlines()]
    invocation, = [call["params"] for call in calls if call["method"] == "turn/start"]
    if replan:
        assert invocation["sandboxPolicy"]["type"] == "readOnly"
        assert not result["response"]["native_loopx"]["effects"]["quota_spent"]
    else:
        assert invocation["sandboxPolicy"]["type"] == "workspaceWrite"
    text = invocation["input"][0]["text"]
    assert incoming["request_id"] in text
    assert "Compare both readings against the independent receipt" in text
    replay, _ = service.submit(sid, agent_id=agent, operation_id="check-inbox", todo_id=None if replan else todo)
    assert replay["turn_id"] == turn["turn_id"]
    assert "Compare both readings against the independent receipt" not in json.dumps(result["response"])


def test_uncertain_read_is_not_retried_or_treated_as_an_empty_inbox(steward, tmp_path, monkeypatch):
    service, session, actor, todo, _, capture = managed_fixture(steward, tmp_path, monkeypatch, "sqlite")
    _, runtime, *_ = steward
    _deliver(runtime, actor)
    reads = []

    def uncertain(*args, **kwargs):
        reads.append(kwargs)
        raise RuntimeError("ambiguous after receipt")

    monkeypatch.setattr(inbox, "read_inbox", uncertain)
    before = capture.stat().st_size
    turn, _ = service.submit(session["session_id"], agent_id=actor["agent_id"], operation_id="uncertain", todo_id=todo)
    response = finish(runtime, turn)["response"]
    assert len(reads) == 1 and reads[0]["attention_only"]
    assert not any(json.loads(line)["method"] == "turn/start" for line in capture.read_bytes()[before:].splitlines())
    outcome = response["native_loopx"]
    assert outcome["result_kind"] == "wait" and outcome["quota_slot_spend_count"] == 0
    assert "original receipts" in response["message"]


def test_all_streams_have_independent_cursors_and_repeated_openings_are_not_walked_again():
    streams = {
        "next_cursor": "requests", "peer_returns": {"next_cursor": "peer"},
        "native_child_results": {"next_cursor": "child"},
        "operation_handoffs": [], "operation_handoff_next_cursor": "operation",
    }
    observed = []

    def read(**args):
        observed.append(args)
        if not args:
            return {"ok": True, **streams}
        if "operation_cursor" in args:
            return {"ok": True, **streams, "operation_handoff_next_cursor": None}
        if args["cursor"] == "requests":
            return {"ok": True, **streams, "next_cursor": None}
        return {"ok": True, "peer_returns": {}, "native_child_results": {}}

    assert len(inbox._read_pages(read)) == 5
    assert observed == [{}, {"cursor": "requests"}, {"cursor": "peer"},
                        {"cursor": "child"}, {"operation_cursor": "operation"}]


@pytest.mark.parametrize("bad", [
    {"ok": False}, {"has_more": True}, {"native_child_results": {"scan_complete": False}},
    {"peer_returns": {"unavailable_count": 1}}, {"next_cursor": "repeat"},
])
def test_an_incomplete_page_or_cyclic_cursor_stops_the_read(bad):
    pages = iter([{"ok": True, "next_cursor": "repeat"}, {"ok": True, "next_cursor": "second"},
                  {"ok": True, **bad}])
    with pytest.raises(ValueError):
        inbox._read_pages(lambda **_: next(pages))


def test_private_capture_reads_the_complete_snapshot_without_reopening_inbox(steward, tmp_path, monkeypatch):
    _, _, actor, _, workspace_file, _ = managed_fixture(steward, tmp_path, monkeypatch)
    _, runtime, *_ = steward
    calls = []
    first = {"ok": True, "items": [{"brief": "资料" * 1300}], "next_cursor": "next"}
    second = {"ok": True, "items": [{"brief": "final request"}]}

    def scoped_read(root, registry, goal, agent, **options):
        assert (root, registry) == (runtime.coordination_runtime_root, runtime.registry_path)
        assert (goal, agent) == (actor["goal_id"], actor["agent_id"])
        assert options["attention_only"] and not options.get("turn_instance_id")
        calls.append(options.get("cursor"))
        return first if len(calls) == 1 else second

    monkeypatch.setattr(inbox, "read_inbox", scoped_read)
    channel = {"required_reads": []}
    authority = {"_work_identity": dict(actor), "interaction_contract": {"agent_channel": channel}}
    scope = dict(authority=authority, runtime_root=runtime.coordination_runtime_root,
                 registry_path=runtime.registry_path, workspace=workspace_file.parent)
    assert inbox.managed_inbox_read(actor=actor, **scope) == ""
    channel["required_reads"].append({
        "kind": "operator_inbox", "source": "turn_start_capability_hook",
        "hook_id": "manager.context_inbox", "capability_id": "manager-context",
        "ordering": "before_work", "command": "not an executable reader",
    })
    for stale in ({"agent_id": "other"}, {"goal_id": "other"}, {"goal_instance_id": "stale"}):
        with pytest.raises(ValueError):
            inbox.managed_inbox_read(actor={**actor, **stale}, **scope)
    assert not calls
    prompt = inbox.managed_inbox_read(actor=actor, **scope)
    opening = json.loads(prompt.split("\n```json\n")[1].split("\n```")[0])
    assert "original Inbox command" not in opening["instruction"]
    reader = opening["command"]
    raw = bytearray()
    while reader:
        part = json.loads(subprocess.check_output(shlex.split(reader), timeout=30))
        assert part["ok"] and part["sha256"] == opening["sha256"]
        assert part["offset"] == len(raw)
        raw.extend(part["content"].encode())
        assert len(raw) == (part["total_bytes"] if part["eof"] else part["next_offset"])
        reader = None if part["eof"] else part["next_command"]
    assert hashlib.sha256(raw).hexdigest() == opening["sha256"].removeprefix("sha256:")
    assert json.loads(raw) == {"pages": [first, second]}
    assert calls == [None, "next"]
