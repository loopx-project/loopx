"""Managed Inbox presentation is independent of task and receipt settlement."""
import json
import shlex

import pytest

from loopx.capabilities.native_chat import managed_inbox_read as inbox
from loopx.control_plane.collaboration.peers import request
from loopx.control_plane.turn_driver.decision_capture import read_context_capture_file
from test_managed_inbox_continuity import _document
from test_managed_turn_operator_inbox import _deliver
from test_native_steward_private import finish, steward as steward_fixture
from test_native_steward_turn_host import managed_fixture

steward = steward_fixture


def _original(view):
    command = shlex.split(view["previously_read"]["select_command"])
    assert command[command.index("--select") + 1] == "<pointer>"
    return read_context_capture_file(command[command.index("--capture-file") + 1],
                                     command[command.index("--capture-sha256") + 1], private=True)[2]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_only_new_requests_need_reading_after_confirmed_observation(steward, tmp_path, monkeypatch, provider):
    confirmation = "f" * 16
    monkeypatch.setattr("loopx.capabilities.manager_context.inbox_delivery.token_hex", lambda _: confirmation)
    monkeypatch.delenv("LOOPX_CONTEXT_DELIVERY", raising=False)
    service, session, actor, todo, _, capture = managed_fixture(
        steward, tmp_path, monkeypatch, provider=provider, validator=False,
        candidate={"result_kind": "wait", "classification": "observation", "inbox_read": confirmation,
                   "summary": "Reviewed incoming messages.", "next_action": "Observe."})
    runtime = steward[1]
    older = _deliver(runtime, actor)
    agent = actor["agent_id"]

    def advance(operation):
        offset = capture.stat().st_size
        turn, created = service.submit(session["session_id"], agent_id=agent, operation_id=operation, todo_id=todo)
        assert created
        outcome = finish(runtime, turn)["response"]["native_loopx"]
        assert outcome["effects"]["host_invoked"] and outcome["status"] == "stopped"
        assert "receiver_followthrough" not in outcome and "inbox_read" not in outcome
        calls = map(json.loads, capture.read_bytes()[offset:].splitlines())
        prompt, = [row["params"]["input"][0]["text"] for row in calls if row["method"] == "turn/start"]
        return _document(prompt)[0]

    first = advance("first")
    assert first["read_confirmation"] == confirmation
    assert [item["request_id"] for item in first["items"]] == [older["request_id"]]
    later = request(runtime.coordination_runtime_root, runtime.registry_path, actor["goal_id"], "peer", agent,
                    "follow-up", {"schema_version": "collaboration_brief_v0", "purpose": "Check another source",
                                  "context": "Read the new measurement", "constraints": [], "inputs": [],
                                  "acceptance": ["Verify findings"], "return_requirement": "Report findings"})
    mixed = advance("second")
    assert [item["request_id"] for item in mixed["items"]] == [later["request_id"]]
    assert mixed["previously_read"]["pending"] == 1
    assert mixed["unfinished_delegations"]["incoming_count"] == 2
    source = _original(mixed)
    entry, = source["history"]
    _, _, page, _, index = entry["pointer"].split("/")
    original = source["pages"][int(page)]["items"][int(index)]
    assert original["request_id"] == older["request_id"]
    assert original["brief"]["purpose"] == "Check the retained artifact"
    assert original["recorded_decision"] is None
    quiet = advance("third")
    assert not quiet["items"] and "read_confirmation" not in quiet
    assert quiet["previously_read"]["pending"] == 2
    assert quiet["unfinished_delegations"]["incoming_count"] == 2


def _actor(**changes):
    return {"goal_id": "g", "goal_instance_id": "life", "agent_id": "member", "session_id": "s", **changes}


def _rows(*, version=1, text="Pending review."):
    return [{"ok": True, "items": [], "peer_returns": {"items": [
        {"request_id": "a" * 64, "agent_id": "sender", "text": text, "read_token": str(version) * 64}]}}]


def _read(tmp_path, pages, **changes):
    actor = _actor(**changes)
    delivery = inbox.ManagedInbox(actor["session_id"])
    return delivery, delivery.opening(pages, actor=actor, runtime_root=tmp_path)[0]


def _settle(delivery, root, *, echo=True, recheck=lambda: None, **changes):
    result = {"ok": True, "result_kind": "validated_progress", "status": "committed",
              "resume_turn_key": "current", "effects": {"host_invoked": True}, **changes}
    delivery.propose(json.dumps({"result_kind": "validated_progress",
                                 "inbox_read": delivery.read_confirmation if echo else "old"}), "current")
    return delivery.apply(result, _actor(), registry_path=root / "registry.json", runtime_root=root, recheck=recheck)


def test_only_confirmed_versions_are_optional_and_current_peer_token_is_recoverable(tmp_path, monkeypatch):
    monkeypatch.delenv("LOOPX_CONTEXT_DELIVERY", raising=False)
    first, fresh = _read(tmp_path, _rows())
    assert fresh["peer_returns"]["items"] and fresh["read_confirmation"]
    # A host fetch, missing confirmation, denied grant, replay or failed validation is not a read.
    def stopped():
        raise ValueError("Stopped recently")

    for kwargs in ({"echo": False}, {"ok": False}, {"status": "failed"}, {"replayed": True},
                   {"result_kind": "wait"}, {"resume_turn_key": "other"}, {"recheck": stopped},
                   {"effects": {"host_invoked": False}}):
        assert _settle(first, tmp_path, **kwargs) is None
        assert _read(tmp_path, _rows())[1]["peer_returns"]["items"]
    assert _settle(first, tmp_path) is None
    _, view = _read(tmp_path, _rows(version=2))
    assert not view["peer_returns"]["items"] and view["previously_read"]["peer_returns"] == 1
    assert _original(view)["pages"] == _rows(version=2)
    for scope in ({"session_id": "new"}, {"agent_id": "other"}, {"goal_id": "other"},
                  {"goal_instance_id": "new"}, {"goal_instance_id": None}):
        assert _read(tmp_path, _rows(), **scope)[1]["peer_returns"]["items"]

    later, changed = _read(tmp_path, _rows(text="Revised result."))
    assert changed["peer_returns"]["items"]
    assert _settle(later, tmp_path) is None
    _settle(first, tmp_path)
    assert "previously_read" in _read(tmp_path, _rows(text="Revised result."))[1]
    assert _read(tmp_path, _rows())[1]["peer_returns"]["items"]

    from loopx.cli_commands import context_machine
    monkeypatch.setattr(context_machine, "capture_context_recovery", lambda *args, **kwargs: {"available": False})
    assert _read(tmp_path, _rows(text="Revised result."))[1]["peer_returns"]["items"]


def test_missing_or_invalid_checkpoint_defaults_to_full_and_cannot_affect_receipts(tmp_path, monkeypatch):
    monkeypatch.delenv("LOOPX_CONTEXT_DELIVERY", raising=False)
    first, view = _read(tmp_path, _rows())
    assert view["read_confirmation"]
    assert _settle(first, tmp_path) is None
    path, = (tmp_path / "context-delivery").glob("*/session.json")
    saved = json.loads(path.read_text())
    assert list(saved) == ["confirmed"] and len(saved["confirmed"]) == 1
    assert "Pending review" not in path.read_text()
    monkeypatch.setenv("LOOPX_CONTEXT_DELIVERY", "off")
    assert _read(tmp_path, _rows())[1] == _rows()[0]
    monkeypatch.delenv("LOOPX_CONTEXT_DELIVERY")
    path.write_text("invalid")
    assert _read(tmp_path, _rows())[1] == _rows()[0]
    path.unlink()
    assert _read(tmp_path, _rows())[1]["peer_returns"]["items"]


def test_quota_and_managed_turn_use_same_message_versions(tmp_path, monkeypatch):
    from loopx.cli_commands.context_machine import capture_context_recovery
    from loopx.capabilities.manager_context.inbox_delivery import InboxOpening, confirm_read

    monkeypatch.delenv("LOOPX_CONTEXT_DELIVERY", raising=False)
    actor = _actor(session_id="codex-app:thread")
    scope = dict(session=actor["session_id"], goal_id="g", goal_instance_id="life", agent_id="member")

    def quota(pages, turn="t1"):
        return InboxOpening(actor["session_id"]).opening(
            pages, actor=actor, runtime_root=tmp_path, capture=capture_context_recovery, turn=turn)[0]

    managed, first = _read(tmp_path, _rows())
    offered = quota(_rows())
    assert first["peer_returns"] == offered["peer_returns"]
    token = offered["read_confirmation"]
    for change in ({"session": "another"}, {"agent_id": "peer"}, {"goal_instance_id": "new"}, {"turn": "t2"}):
        with pytest.raises(ValueError):
            confirm_read(tmp_path, **{**scope, "turn": "t1", **change}, token=token)
    confirm_read(tmp_path, **scope, turn="t1", token=token)
    # Quota confirmation cannot suppress the same member's other session.
    assert _read(tmp_path, _rows())[1]["peer_returns"]["items"]
    _settle(managed, tmp_path)
    for pages, changed in ((_rows(version=2), False), (_rows(text="A replacement."), True)):
        native = quota(pages, turn="t2")
        turn = _read(tmp_path, pages)[1]
        assert bool(native["peer_returns"]["items"]) == bool(turn["peer_returns"]["items"]) == changed
        if not changed:
            assert _original(native)["pages"] == _original(turn)["pages"] == pages
