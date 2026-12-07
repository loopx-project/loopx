import json
from threading import Lock
from unittest.mock import Mock

import pytest

from loopx.extensions.lark import managed_session_inbox as inbox


@pytest.mark.parametrize("verified", [False, True])
def test_source_receipt_precedes_ack_and_pending_source_does_not_starve_peer(monkeypatch, verified):
    actor = {"goal_id": "project", "session_id": "original", "agent_id": "employee", "workspace_path": "/tmp"}
    service = Mock()
    session = {"goal_id": "project", "managed_agent_id": "employee", "continue_goal": True, "continuation_reply_route": "updates"}
    service.store.load_session.return_value = session
    service.controller._session_adapter_lock.return_value = Lock()
    events = [{"event_id": "ev-" + mid, "message_id": mid, "route_key": route,
               "addressed_to_bot": True, "reply_to_bot": False, "content": "question"}
              for mid, route in [("foreign", "other"), ("pending", "updates"), ("ready", "updates")]]
    responses = iter([("pending", "pending"), ("ready", "reply")])

    def retained(*args):
        mid, disposition = next(responses)
        return {"status": "completed", "response": {"message": json.dumps({
            "message_id": mid, "disposition": disposition, "text": "reviewed"})}}

    service.store.turn_for_client.side_effect = retained
    effects = []

    def provider(controller, actor, op, *options):
        if op == "drain":
            return {"items": events}
        effects.append((op, list(options)))
        return {"reply_verified": verified}

    monkeypatch.setattr(inbox, "_inbox", provider)
    guard = {"effective_action": "lark_inbox_reply_due", "work_lane_contract": {
        "obligation": "drain_lark_inbox_reply_due", "must_attempt_work": True}}
    assert inbox.handle_managed_inbox(service, actor, guard) is None
    assert [op for op, _ in effects] == (["reply", "ack"] if verified else ["reply"])
    assert all("ready" in options for _, options in effects)
    session["continuation_reply_route"] = None
    assert inbox.handle_managed_inbox(service, actor, guard) is None
    assert service.store.turn_for_client.call_count == 2


def test_worker_admission_recognizes_own_accepted_turn_only(monkeypatch):
    service = Mock()
    actor = {"goal_id": "goal", "agent_id": "agent", "workspace_path": "/tmp", "session_id": "sid"}
    row = {"continue_goal": True, "goal_id": "goal", "managed_agent_id": "agent", "continuation_reply_route": "updates"}
    event = {"event_id": "event", "message_id": "message", "content": "question"}
    service.store.load_session.return_value = row
    service.store.turn_for_client.return_value = None
    service.submit.return_value = ({"turn_id": "accepted"}, True)
    monkeypatch.setattr(inbox, "_source_items", lambda *args: [event])
    guard = {"effective_action": "lark_inbox_reply_due"}
    assert inbox.handle_managed_inbox(service, actor, guard) == {"turn_id": "accepted"}
    service.submit.assert_called_once_with("sid", agent_id="agent", operation_id=inbox._key(event),
                                           _automatic=True, _inbox_route="updates")
    service.controller.submit_turn.assert_not_called()
    row["active_turn_id"] = "accepted"
    request = {"actor": actor, "inbox_read": {"operation_id": inbox._key(event), "route": "updates"}}
    plan = {"ok": True, "status": "capability_action_required", "work_contract": guard, "capability_action": {
        "intent": {"schema_version": "operator_inbox_turn_read_v0", "goal_id": "goal", "agent_id": "agent"}}}
    adapter = Mock()
    adapter.session._launch_guard = None

    def start(message, sink, policy):
        assert policy == {"type": "readOnly", "networkAccess": False}
        with adapter.session._launch_guard():
            pass
        row["active_turn_id"] = "unrelated"
        with pytest.raises(ValueError, match="another turn"), adapter.session._launch_guard():
            pass
        return {"message": "pending"}

    adapter.start_native_task_turn.side_effect = start
    assert inbox.run_inbox_read(service, request, plan, adapter, None, "accepted")["message"] == "pending"
    assert adapter.session._launch_guard is None


def test_mixed_collector_page_requires_material_owners_pending_disposition(monkeypatch):
    events = [{"event_id": mid, "message_id": mid, "content": "feedback"}
              for mid in ["disabled-route", "already-settled", "pending"]]

    def provider(controller, actor, op, *options):
        if op == "drain":
            return {"items": events}
        assert op == "material-read"
        return {"status": {"disabled-route": "not_material_review", "already-settled": "committed",
                           "pending": "pending"}[options[-1]]}

    guard = {"effective_action": "operator_inbox_material_review_due", "work_lane_contract": {
        "obligation": "drain_operator_inbox_material_review_due", "must_attempt_work": True}}
    monkeypatch.setattr(inbox, "_inbox", provider)
    assert [item["message_id"] for item in inbox._source_items(Mock(), {}, guard, None)] == ["pending"]


def test_follow_up_records_verified_todo_from_registered_actor(monkeypatch):
    from loopx.capabilities.native_chat import steward_commands

    actor = {"goal_id": "goal", "agent_id": "worker", "session_id": "sid", "workspace_path": "/tmp"}
    service = Mock()
    service.store.load_session.return_value = {"continue_goal": True, "goal_id": "goal", "managed_agent_id": "worker"}
    service.controller._session_adapter_lock.return_value = Lock()
    service.store.turn_for_client.return_value = {"status": "completed", "response": {
        "message": json.dumps({"message_id": "message", "disposition": "follow_up", "text": "Check feedback"})}}
    event = {"message_id": "message", "event_id": "event", "content": "feedback"}
    monkeypatch.setattr(inbox, "_source_items", lambda *args: [event])
    effect = Mock()
    monkeypatch.setattr(inbox, "_inbox", effect)
    create = Mock(return_value={"todo_id": "todo"})
    monkeypatch.setattr(steward_commands, "native_command", create)
    inbox.handle_managed_inbox(service, actor, {"effective_action": "operator_inbox_material_review_due"})
    arguments = create.call_args.args[1]
    assert "--agent-id" not in arguments
    assert arguments[arguments.index("--claimed-by") + 1] == "worker"
    options = effect.call_args.args
    assert json.loads(options[options.index("--effect-receipt-json") + 1])["effect_id"] == "todo"
    effect.reset_mock()
    create.return_value = {}
    with pytest.raises(ValueError, match="no Goal Todo receipt"):
        inbox.handle_managed_inbox(service, actor, {"effective_action": "operator_inbox_material_review_due"})
    effect.assert_not_called()


def test_attachment_only_material_uses_the_original_capture(tmp_path, monkeypatch):
    from tests.extensions.test_operator_inbox_material_review import _config, _ingest
    from loopx.extensions.lark.routed_inbox import inspect_routed_lark_event_inbox, read_routed_material_review

    config = _config(tmp_path)
    _ingest(tmp_path, config)

    def provider(controller, actor, operation, *args):
        if operation == "drain":
            return inspect_routed_lark_event_inbox(project=tmp_path, config_path=config)
        assert operation == "material-read"
        return read_routed_material_review(project=tmp_path, config_path=config, message_id=args[-1])

    monkeypatch.setattr(inbox, "_inbox", provider)
    guard = {"effective_action": "operator_inbox_material_review_due", "work_lane_contract": {
        "obligation": "drain_operator_inbox_material_review_due", "must_attempt_work": True}}
    text, attachment = inbox._source_items(Mock(), {}, guard, None)
    assert text["message_id"] == "om_material_text" and "attachment_count" not in text
    assert attachment["message_id"] == "om_material_attachment"
    assert attachment["event_id"] == "evt_material_attachment" and attachment["content"] == ""
    assert attachment["attachment_count"] == 1
