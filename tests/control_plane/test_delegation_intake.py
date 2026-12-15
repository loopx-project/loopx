"""Read receipts order the same delegation for attached Quota and a Turn on both providers."""
import json

import pytest

from loopx.control_plane.collaboration.peers import request
from test_dated_vision_wait_cli import (
    AGENT, GOAL, cli, fixture, initialize_canonical_source_fixture, isolated_effect as isolated_fixture,
)

from test_request_amendment_recovery import BRIEF, _basis, _control, _request, source_goal as source_goal

isolated_effect = isolated_fixture


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_already_seen_pending_request_cannot_hide_new_intake(tmp_path, isolated_effect, provider):
    registry, runtime, state = fixture(tmp_path, with_vision=False)
    settings = json.loads(registry.read_text())
    settings["goals"][0]["coordination"]["registered_agents"].append("peer")
    registry.write_text(json.dumps(settings))
    initialize_canonical_source_fixture(runtime, GOAL, state_path=state, provider=provider)
    scope = ("--goal-id", GOAL, "--agent-id", AGENT)

    def call(*args):
        code, result = cli(registry, runtime, *args)
        assert code == 0, result
        return result

    def send(operation):
        result = request(runtime, registry, GOAL, "peer", AGENT, operation, {
            "schema_version": "collaboration_brief_v0", "purpose": "Verify " + operation,
            "context": "A new artifact is available.", "constraints": [], "inputs": [],
            "acceptance": ["Verify the artifact."], "return_requirement": "Report the outcome.",
        })
        assert result["ok"]
        return result["request_id"]

    def decision():
        return call("quota", "should-run", "--codex-app", "--dry-run", "--context-delivery", "off", *scope)

    def trigger(guard):
        assert guard["effective_action"] == "autonomous_replan_required"
        item, = guard["autonomous_replan_obligation"]["triggers"]
        assert item["kind"] == "unlinked_incoming_delegation"
        return item["frontier_revision"]

    a, b = send("check-a"), send("check-b")
    first = trigger(decision()).split(":")[0]
    assert first in (a, b)
    second = b if first == a else a
    call("manager-inbox", "read", *scope, "--request-id", first)
    guard = decision()
    assert trigger(guard) == second + ":1"
    plan = call("turn", "plan", "--host", "codex-cli", "--session-scope", "agent",
                "--turn-instance-id", "review-new", *scope)
    assert plan["route"]["kind"] == "replan_required"
    assert guard["replan_action_packet"]["obligation_id"] == plan["work_contract"]["replan_action_packet"]["obligation_id"]
    # Planning and preview alone do not consume a message or resolve the original.
    assert trigger(decision()) == second + ":1"
    original = call("manager-inbox", "read", *scope, "--request-id", first)
    assert original["items"][0]["request_id"] == first
    assert original["items"][0]["inbox_state"] == "pending"



def test_receiver_supply_is_per_revision_even_during_a_correction(source_goal):
    from loopx.capabilities.native_chat.managed_inbox_read import ManagedInbox
    from loopx.control_plane.collaboration.peers import read_inbox
    from loopx.control_plane.collaboration.turn_context_observation import read_delegation_turn_context

    f = source_goal
    actor = {**f["ref"], "agent_id": "agent-a"}
    scope = f["runtime"], f["registry"], actor["goal_id"], actor["agent_id"]

    def revise(rid, version):
        view = _control(f, rid, "inspect")["view"]
        _control(f, rid, "revise", {
            "operation_id": f"correct-{rid}-{version}", **_basis(view),
            "brief": {**BRIEF, "context": f"Check the input at revision {version}."},
            "reason": "The artifact changed.",
        })

    current = _request(f)["request_id"]
    changed = request(f["runtime"], f["registry"], actor["goal_id"], "agent-b", "agent-a",
                      "another-check", BRIEF, caller_goal_ref=f["ref"])["request_id"]
    for rid in (current, changed):
        revise(rid, 2)
    page = read_inbox(*scope, attention_only=True, defer_request_receipts=True)
    receiver = ManagedInbox()
    receiver.deferred_supply = True
    receiver.capture([page], actor)
    assert {rid: row["request_revision"] for rid, row in receiver.items.items()} == {current: 2, changed: 2}
    revise(changed, 3)
    receiver.propose(json.dumps({"result_kind": "wait", "inbox_actions": [
        {"request_id": current, "decision": "adopt", "reason": "I can check this version."},
    ]}), "current")
    result = {"resume_turn_key": "current", "status": "stopped", "result_kind": "wait", "ok": True,
              "effects": {"host_invoked": True}}
    summary = receiver.apply(result, actor, registry_path=f["registry"], runtime_root=f["runtime"], recheck=lambda: None)
    assert summary["decisions"] == 1
    planning = read_delegation_turn_context(*scope)["unfinished_delegations"]["planning_request"]
    assert planning["request_id"] == changed and planning["request_revision"] == 3 and planning["unsupplied"] is True
