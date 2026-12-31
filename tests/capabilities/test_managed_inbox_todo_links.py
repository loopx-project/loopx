"""A managed review and attached Quota name the same existing Core work."""
import json

import pytest

from loopx.capabilities.manager_context.tracking import query
from loopx.capabilities.native_chat import managed_inbox_read as inbox
from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter
from loopx.capabilities.native_chat.conversation_bindings import ChatConversationBindings
from loopx.configure_goal import configure_goal
from loopx.control_plane.effect_runtime import EffectRuntimeResponseAmbiguous
from test_managed_replan_refresh import _decision
from test_managed_turn_operator_inbox import _deliver, _worker_inbox
from test_native_steward_private import finish, steward as steward_fixture
from test_native_steward_turn_host import cli, managed_fixture

steward = steward_fixture


def _add(runtime, goal, agent, text):
    return cli(runtime, "todo", "add", "--goal-id", goal, "--role", "agent", "--claimed-by", agent,
               "--text", text, "--action-kind", "validate", "--execute")["todo_id"]


def _record(runtime, goal, rid):
    row, = query(runtime.coordination_runtime_root, runtime.registry_path, goal_ids=[goal], owner_scope=True,
                 request_id=rid)["rows"]
    return row


@pytest.mark.parametrize("provider,lost", [
    ("file", None), ("sqlite", None), ("file", "once"), ("sqlite", "once"),
    ("sqlite", "changed"), ("sqlite", "persistent"),
    ("file", "supply"), ("sqlite", "action"), ("sqlite", "revoked"),
    ("sqlite", "unavailable"), ("sqlite", "write"),
])
def test_managed_review_can_name_existing_work_and_attached_can_revisit_it(
    steward, tmp_path, monkeypatch, provider, lost,
):
    service, session, actor, initial, _, _ = managed_fixture(steward, tmp_path, monkeypatch, provider)
    _, runtime, *_ = steward
    sid, goal, agent = session["session_id"], actor["goal_id"], actor["agent_id"]
    assert configure_goal(registry_path=runtime.registry_path, goal_id=goal,
                          execution_replan_after_turns=1, execute=True)["ok"]
    turn, _ = service.submit(sid, agent_id=agent, operation_id="advance", todo_id=initial)
    assert finish(runtime, turn)["response"]["native_loopx"]["status"] == "committed"
    task = _add(runtime, goal, agent, "Check the retained artifact.")
    rid = _deliver(runtime, actor, allow_workspace=True)["request_id"]
    prompts = []
    core = ChatConversationBindings._core
    reads = []
    # Admission after the reply, before recording the read, then before adoption.
    lose_at = {"supply": 2, "action": 3, "revoked": 3, "unavailable": 3, "write": None}.get(lost, 1)
    writes = []
    record = inbox.ManagedInbox._record

    def write(receiver, action, *args, **kwargs):
        writes.append(action["request_id"])
        record(receiver, action, *args, **kwargs)
        if lost == "write":
            raise EffectRuntimeResponseAmbiguous("inbox-write", timeout=10)

    def readback(operation, params, **kwargs):
        if prompts and operation == "collaboration.session.managed_turn.admit" and params.get("turn"):
            reads.append((params["turn"]["turn_id"], "queued_turn_count" in params))
            if (lost == "changed" and len(reads) == 2) or (lost == "revoked" and len(reads) == 4):
                params = {**params, "turn": {**params["turn"], "turn_id": "0" * 32}}
            result = core(operation, params, **kwargs)
            if len(reads) == lose_at or lost == "persistent" or (lost == "unavailable" and len(reads) >= 3):
                raise EffectRuntimeResponseAmbiguous(operation, timeout=10)
            return result
        return core(operation, params, **kwargs)

    monkeypatch.setattr(inbox.ManagedInbox, "_record", write)
    if lost:
        monkeypatch.setattr(ChatConversationBindings, "_core", staticmethod(readback))

    def review(adapter, prompt, sink, policy, **kwargs):
        with adapter.session._launch_guard():
            assert policy["type"] == "workspaceWrite"
            assert rid in _worker_inbox(prompt)
            prompts.append(prompt)
            context, _ = json.JSONDecoder().raw_decode(
                prompt.split("Steward governance replan context (data):\n", 1)[1])
            reply = _decision(context)
            reply["inbox_actions"] = [{"request_id": rid, "decision": "adopt",
                                       "reason": "The follow-up is already owned.", "related_todo_ids": [task]}]
            return {"message": json.dumps(reply)}

    monkeypatch.setattr(CodexAppServerAdapter, "start_native_task_turn", review)
    args = dict(agent_id=agent, operation_id="review-delegation")
    check, _ = service.submit(sid, **args)
    result = finish(runtime, check)["response"]["native_loopx"]
    if lost:
        assert reads[:2] == [(check["turn_id"], False)] * 2 and len(prompts) == 1
    if lost in ("persistent", "changed"):
        assert len(reads) == 2
        assert result["status"] == "failed" and result["result_kind"] == "host_failure"
        assert not result["effects"]["quota_spent"] and not result["effects"]["state_written"]
        assert not _record(runtime, goal, rid).get("linked_todos")
        return
    assert result["result_kind"] == "replan_required" and result["status"] == "committed"
    assert result["quota_slot_spend_count"] == 1 and result["effects"]["quota_spent"]
    if lost in ("revoked", "unavailable", "write"):
        assert result["receiver_followthrough"]["unconfirmed"] == 1
        assert writes == ([rid] if lost == "write" else [])
        assert bool(_record(runtime, goal, rid).get("linked_todos")) == (lost == "write")
        assert len(reads) == (3 if lost == "write" else 4)
        return
    if lost in ("supply", "action"):
        assert len(reads) == 4
    assert writes == [rid]
    assert result["receiver_followthrough"] == {"decisions": 1, "linked": 1, "queued": 0, "unconfirmed": 0}
    assert len(prompts) == 1 and "related_todo_ids" in prompts[0]
    before = _record(runtime, goal, rid)
    assert before["decision"]["status"] == "adopt" and not before["return_replies"]
    assert [link["todo_id"] for link in before["linked_todos"]] == [task]
    assert before["inbox_state"] == "awaiting_conclusion"
    scope = ["--goal-id", goal, "--agent-id", agent, "--request-id", rid]
    # The attached command resolves the same request and the same task set.
    cli(runtime, "manager-inbox", "link", *scope, "--related-todo-id", task)
    replay, _ = service.submit(sid, **args)
    assert replay["turn_id"] == check["turn_id"] and len(prompts) == 1
    assert steward[0].load_turn(sid, check["turn_id"])["response"]["native_loopx"] == result
    assert _record(runtime, goal, rid)["linked_todos"] == before["linked_todos"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_explicit_links_require_committed_review_and_current_ownership(steward, tmp_path, monkeypatch, provider):
    _, _, actor, task, _, _ = managed_fixture(steward, tmp_path, monkeypatch, provider)
    _, runtime, *_ = steward
    root, registry = runtime.coordination_runtime_root, runtime.registry_path
    goal, agent = actor["goal_id"], actor["agent_id"]
    rid = _deliver(runtime, actor)["request_id"]
    other = _add(runtime, goal, "peer", "Reserved for a different receiver.")
    second = _add(runtime, goal, agent, "A distinct validation.")
    adoption = {"request_id": rid, "decision": "adopt", "reason": "Check the retained artifact."}
    admitted = {"ok": True, "result_kind": "replan_required", "status": "committed",
                "resume_turn_key": "bound", "effects": {"host_invoked": True}}

    def attempt(action, *, outcome=admitted, changed=None):
        page = inbox.read_inbox(root, registry, goal, agent, attention_only=True)
        if changed:
            page["items"][0].update(changed)
        receiver = inbox.ManagedInbox()
        assert receiver.capture([page], {"goal_id": goal, "agent_id": agent})
        receiver.propose(json.dumps({"result_kind": outcome["result_kind"], "inbox_actions": [action]}), "bound")
        return receiver.apply(outcome, actor, registry_path=registry, runtime_root=root, recheck=lambda: None)

    named = {**adoption, "related_todo_ids": [task]}
    for value in (None, task, [], [None], [3], ["invalid"], [task, task], [f"todo_item{i}" for i in range(17)]):
        assert attempt({**adoption, "related_todo_ids": value})["unconfirmed"] == 1
    for action in (named | {"link_current_todo": True}, named | {"decision": "defer"},
                   named | {"decision": "reject"}, named | {"agent_id": "peer"}):
        assert attempt(action)["unconfirmed"] == 1
    assert attempt(named, outcome=admitted | {"status": "stopped", "result_kind": "wait"})["unconfirmed"] == 1
    assert attempt(named, changed={"request_revision": 2})["unconfirmed"] == 1
    for change in ({"replayed": True}, {"status": "failed"}, {"effects": {"host_invoked": False}}):
        assert attempt(named, outcome=admitted | change) is None
    assert _record(runtime, goal, rid)["decision"]["status"] == "not_recorded"
    assert attempt(adoption)["decisions"] == 1
    for invalid in (other, "todo_unknown"):
        outcome = attempt({"request_id": rid, "related_todo_ids": [task, invalid],
                           "phase": "conclusion", "reply_text": "Do not send."})
        assert outcome == {
            "decisions": 0, "linked": 0, "queued": 0, "unconfirmed": 1, "reason": "record_failed",
        }
        row = _record(runtime, goal, rid)
        assert not row["linked_todos"] and not row["return_replies"]
    action = {"request_id": rid, "related_todo_ids": [task, second]}
    assert attempt(action) == {"decisions": 0, "linked": 1, "queued": 0, "unconfirmed": 0}
    assert {link["todo_id"] for link in _record(runtime, goal, rid)["linked_todos"]} == {task, second}
