"""Checked peer conclusions from a managed work Turn use the ordinary Inbox receipts."""

import json

import pytest

from loopx.capabilities.native_chat import managed_inbox_read as inbox
from loopx.control_plane.collaboration.inbox import acknowledge
from loopx.control_plane.collaboration.peers import read_inbox, request, return_result
from test_native_steward_private import steward as steward_fixture
from test_native_steward_turn_host import managed_fixture

steward = steward_fixture


@pytest.mark.parametrize("conflict", [False, True])
def test_operation_continuation_can_repeat_offers_without_masking_other_results(conflict):
    # An operation cursor follows a different stream and may include the first
    # peer page again. Ambiguous tokens never authorize either version.
    first = {"request_id": "a" * 64, "read_token": "1" * 64, "text": "Checked the source."}
    other = {**first, "request_id": "b" * 64}
    repeated = {**first, "result_key": "conclusion"}
    if conflict:
        repeated["read_token"] = "2" * 64

    def read(*, operation_cursor=None):
        if operation_cursor is None:
            return {"ok": True, "peer_returns": {"items": [first, other]}, "operation_handoff_next_cursor": "more"}
        assert operation_cursor == "more"
        return {"ok": True, "peer_returns": {"items": [repeated, other, first]}}

    receiver = inbox.ManagedInbox()
    receiver.work_turn_key = "sha256:" + "4" * 64
    receiver.capture(inbox._read_pages(read), {"todo_id": "task"})
    assert receiver.peer_returns == [
        {"request_id": row["request_id"], "result_key": "conclusion", "read_token": row["read_token"]}
        for row in ([other] if conflict else [first, other])
    ]


def _peer(steward, tmp_path, monkeypatch, provider):
    service, session, actor, todo, workspace, capture = managed_fixture(steward, tmp_path, monkeypatch, provider)
    runtime = steward[1]
    root, registry = runtime.coordination_runtime_root, runtime.registry_path
    config = json.loads(registry.read_text())
    goal, agent = actor["goal_id"], actor["agent_id"]
    entry = next(row for row in config["goals"] if row["id"] == goal)
    entry["coordination"]["registered_agents"].append("peer")
    registry.write_text(json.dumps(config))
    sent = request(root, registry, goal, agent, "peer", "check", {
        "schema_version": "collaboration_brief_v0", "purpose": "Check readiness independently",
        "context": "Check the source and report evidence", "constraints": [], "inputs": [],
        "acceptance": ["Verify readiness"], "return_requirement": "Return the result",
    })
    rid = sent["request_id"]
    acknowledge(root, goal, "peer", rid, "adopt", "Check the source", registry=registry)
    return_result(root, goal, "peer", rid, "The peer checked the actual source.", registry=registry)
    return service, session, actor, todo, workspace, capture, rid


def _authority(actor, todo):
    return {
        "_work_identity": {"goal_id": actor["goal_id"], "agent_id": actor["agent_id"], "todo_id": todo},
        "interaction_contract": {"agent_channel": {"required_reads": [{
            "kind": "operator_inbox", "source": "turn_start_capability_hook", "ordering": "before_work",
            "hook_id": "manager.context_inbox", "capability_id": "manager-context",
        }]}},
    }


def _peer_item(prompt):
    import shlex

    from loopx.control_plane.turn_driver.decision_capture import read_context_capture_file, read_context_read_reference

    view = json.loads(prompt.split("\n```json\n")[1].split("\n```")[0])
    if view.get("read_complete") is False:
        parts = shlex.split(view["command"])
        if "--reference-file" in parts:
            ref = read_context_read_reference(parts[parts.index("--reference-file") + 1])[1]
            path = ref["path"]
        else:
            path = parts[parts.index("--capture-file") + 1]
        _, _, view = read_context_capture_file(path, view["sha256"], private=True)
    result, = [item for page in view.get("pages", [view]) for item in page.get("peer_returns", {}).get("items", [])]
    return result


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_full_result_can_be_deferred_then_consumed_once_in_a_later_turn(steward, tmp_path, monkeypatch, provider):
    _, _, actor, todo, workspace, _, rid = _peer(steward, tmp_path, monkeypatch, provider)
    runtime = steward[1]
    root, registry = runtime.coordination_runtime_root, runtime.registry_path
    scope = dict(runtime_root=root, registry_path=registry)
    key = "sha256:" + "a" * 64
    current = inbox.ManagedInbox()
    prompt = inbox.managed_inbox_read(
        **scope, actor=actor, authority=_authority(actor, todo), workspace=workspace.parent,
        receiver=current, work_turn_key=key,
    )
    assert _peer_item(prompt)["text"] == "The peer checked the actual source."
    assert "acknowledge_command" not in _peer_item(prompt)
    assert "read_token" in prompt
    assert "disposition" in prompt

    def pending():
        return read_inbox(root, registry, actor["goal_id"], actor["agent_id"])["peer_returns"]["items"]

    def submit(receiver, turn, action, *, status="committed", kind="validated_progress", invoked=True):
        receiver.propose(json.dumps({"result_kind": kind, "inbox_actions": [action]}), turn)
        return receiver.apply({"ok": True, "resume_turn_key": turn, "status": status,
                               "result_kind": kind, "effects": {"host_invoked": invoked}},
                              actor, **scope, recheck=lambda: None)

    preview, = pending()
    assert preview["request_id"] == rid and "read_token" not in preview
    item = _peer_item(prompt)
    assert item["result_key"] == "conclusion" and "result_key" not in preview
    action = {field: item[field] for field in ("request_id", "result_key", "read_token")}
    action["disposition"] = "accepted"
    missing_key = {field: value for field, value in action.items() if field != "result_key"}
    assert submit(current, key, missing_key)["unconfirmed"] == 1
    assert submit(current, key, action, invoked=False) is None
    assert submit(current, key, action, kind="replan_required")["unconfirmed"] == 1
    assert submit(current, "foreign", action)["unconfirmed"] == 1
    assert submit(current, key, action, status="failed") is None
    assert submit(current, key, action, status="stopped", kind="wait")["unconfirmed"] == 1
    assert submit(current, key, action | {"read_token": "wrong"})["unconfirmed"] == 1
    assert submit(current, key, action | {"disposition": "deferred"})["deferred"] == 1
    assert len(pending()) == 1
    next_key = "sha256:" + "b" * 64
    fresh = inbox.ManagedInbox()
    new_prompt = inbox.managed_inbox_read(
        **scope, actor=actor, authority=_authority(actor, todo), workspace=workspace.parent,
        receiver=fresh, work_turn_key=next_key,
    )
    updated = _peer_item(new_prompt)
    assert item["read_token"] != updated["read_token"]
    assert submit(current, key, action)["unconfirmed"] == 1
    assert submit(fresh, next_key, action)["unconfirmed"] == 1
    assert len(pending()) == 1
    accepted = action | {"read_token": updated["read_token"]}
    assert submit(fresh, next_key, accepted)["consumed"] == 1
    assert not read_inbox(root, registry, actor["goal_id"], actor["agent_id"]).get("peer_returns")
    assert not submit(fresh, next_key, accepted).get("consumed")
