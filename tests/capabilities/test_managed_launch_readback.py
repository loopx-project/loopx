"""Conditional first wake through the native-turn transport and real Session store."""
from types import SimpleNamespace

import pytest

from loopx.capabilities.native_chat.queue_api import ChatQueueRequestMixin
from loopx.capabilities.native_chat.steward_managed_mode import ManagedSessionTurn
from tests.test_native_steward_private import finish, steward as steward
from tests.test_native_steward_turn_host import managed_fixture


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_first_wake_does_not_overwrite_a_newer_pause(steward, tmp_path, monkeypatch, provider):
    _, session, actor, _, _, capture = managed_fixture(steward, tmp_path, monkeypatch, provider)
    sid, agent = session["session_id"], actor["agent_id"]
    store, controller, *_ = steward
    before = capture.read_bytes()
    post = native_post(controller, sid, agent)

    def current():
        return store.load_session(sid)

    def inspecting():
        return ManagedSessionTurn(controller).inspect(sid, agent_id=agent)

    stamp = store.public_session(current())["updated_at"]
    assert inspecting()["continuation_paused"] is False
    assert "continue_goal" not in store.public_session(current())
    status, prepared = post(prepare_continuation=True)
    assert status == 200 and prepared["can_guard_launch"] is True
    assert current()["updated_at"] == stamp
    enable = {"continue_goal": True, "if_session_updated_at": stamp}
    # Another client turns on continuation and pauses while the first write is in flight.
    admit = ManagedSessionTurn.admit
    with monkeypatch.context() as mp:
        def pause_after_admission(self, *args, **kwargs):
            result = admit(self, *args, **kwargs)
            store.update_session(sid, continue_goal=True)
            store.update_session(sid, continue_goal=False)
            return result

        mp.setattr(ManagedSessionTurn, "admit", pause_after_admission)
        assert post(**enable)[0] == 409
    paused = current()
    assert paused["continue_goal"] is False and paused["updated_at"] != stamp
    for invalid in (None, "", 1, True, {}, stamp):
        assert post(continue_goal=True, if_session_updated_at=invalid)[0] == 409
    assert "continue_goal" not in store.public_session(paused)
    assert inspecting()["continuation_paused"] is True
    assert post(prepare_continuation=True)[0] == 200
    assert inspecting()["continuation_paused"] is True
    fresh = paused["updated_at"]
    assert post(continue_goal=False, if_session_updated_at=fresh)[0] == 409
    assert post(continue_goal=True, if_session_updated_at=fresh, reply_routes=[])[0] == 409
    assert current() == paused
    assert post(continue_goal=True, if_session_updated_at=fresh)[0] == 200
    enabled = current()
    assert enabled["continue_goal"] is True
    assert inspecting()["continuation_paused"] is False
    assert post(continue_goal=True, if_session_updated_at=enabled["updated_at"])[0] == 409
    assert current() == enabled
    assert post(continue_goal=False)[0] == 200
    assert current()["continue_goal"] is False
    assert capture.read_bytes() == before


def native_post(controller, sid, agent):
    handler = ChatQueueRequestMixin()
    handler.server = SimpleNamespace(runtime_controller=controller)

    def post(**fields):
        responses = []
        handler._read_json = lambda: {"agent_id": agent, **fields}
        handler._send_json = lambda value, status=200: responses.append((status, value))
        handler._send_error = lambda message, status, **kw: responses.append((status, message))
        handler._managed_native_turn(sid, execute=True)
        response, = responses
        return response

    return post


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_first_manual_turn_preserves_a_pause_during_admission(steward, tmp_path, monkeypatch, provider):
    _, session, actor, _, _, capture = managed_fixture(steward, tmp_path, monkeypatch, provider)
    store, controller, *_ = steward
    sid = session["session_id"]
    post = native_post(controller, sid, actor["agent_id"])
    initial = store.load_session(sid)
    stamp = initial["updated_at"]
    before = capture.read_bytes()
    history = store.messages(sid)
    request = {"operation_id": "manual-first", "if_session_updated_at": stamp}
    admit = ManagedSessionTurn.admit
    paused = None

    def pause_after_admission(self, *args, **kwargs):
        nonlocal paused
        result = admit(self, *args, **kwargs)
        store.update_session(sid, continue_goal=True)
        paused = store.update_session(sid, continue_goal=False)
        return result

    with monkeypatch.context() as mp:
        mp.setattr(ManagedSessionTurn, "admit", pause_after_admission)
        assert post(**request)[0] == 409
    assert paused and paused["updated_at"] != stamp
    for invalid in (None, "", 1, True, {}, stamp):
        assert post(operation_id="manual-first", if_session_updated_at=invalid)[0] == 409
    request["if_session_updated_at"] = paused["updated_at"]
    assert post(**request, todo_id="other")[0] == 409
    assert store.load_session(sid) == paused
    assert store.messages(sid) == history
    assert store.turn_for_client(sid, "managed.manual-first") is None
    assert capture.read_bytes() == before

    # A new explicit request may proceed. Retrying its old stamp must only recover its receipt.
    status, accepted = post(**request)
    assert status == 202 and accepted["created"] is True
    completed = finish(controller, accepted["turn"])
    assert completed["status"] == "completed"
    after = capture.read_bytes()
    assert after[len(before):].count(b'"turn/start"') == 1
    status, replay = post(**request)
    assert status == 202 and replay["created"] is False
    assert replay["turn"]["turn_id"] == accepted["turn"]["turn_id"]
    assert capture.read_bytes() == after
    assert not store.load_session(sid).get("continue_goal")

    # Simulate a peer finishing this operation between the optimistic lookup and
    # the store's locked read. The terminal receipt must not reach dispatch again.
    lookup = store.turn_for_client
    with monkeypatch.context() as mp:
        def miss_once(*args, **kwargs):
            mp.setattr(store, "turn_for_client", lookup)
            return None

        mp.setattr(store, "turn_for_client", miss_once)
        mp.setattr(ManagedSessionTurn, "_dispatch_accepted_turn", lambda *_: pytest.fail("duplicate dispatch"))
        request["if_session_updated_at"] = store.load_session(sid)["updated_at"]
        status, raced = post(**request)
        assert status == 202 and raced["created"] is False
        assert raced["turn"]["turn_id"] == accepted["turn"]["turn_id"]
    assert capture.read_bytes() == after
