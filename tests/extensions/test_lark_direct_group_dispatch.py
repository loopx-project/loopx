"""Real binding/inbox/receipt checks; model and provider replies are doubles."""

import json
from contextlib import closing
from datetime import UTC, datetime

import pytest
from test_chat_ordinary_project import ordinary  # noqa: F401

from loopx.extensions.lark import goal_topic_runtime as runtime
from loopx.extensions.lark.goal_channel_contracts import (
    binding_for_goal,
    normalize_lark_topic_event_rejection_reason,
    read_goal_channel_binding,
)
from loopx.extensions.lark.goal_channel_targets import read_goal_channel_targets
from loopx.extensions.lark.goal_topic_connections import connect_lark_goal_topic
from test_lark_goal_topic_connections import CHAT_ID, _manager_fixture
from test_lark_goal_topic_runtime import _reply_runner


def _direct_connection(tmp_path):
    kwargs, _, bindings = _manager_fixture(tmp_path)
    binding = binding_for_goal(bindings, "goal-alpha")
    assert binding is not None
    connect_lark_goal_topic(
        **{**kwargs, "connection_id": binding["connection_id"]},
        session_id="manager-session",
        conversation_kind="manager",
        turn_trigger="human_messages",
    )
    return {
        "target_payload": read_goal_channel_targets(kwargs["target_path"]),
        "binding_payloads": {
            "goal-alpha": read_goal_channel_binding(kwargs["binding_path"])
        },
        "runtime_root": tmp_path / "runtime",
    }


def _event(message_id, text):
    return {
        "chat_id": CHAT_ID,
        "event_id": "evt_" + message_id,
        "message_id": message_id,
        "sender_type": "user",
        "sender_id": "ou_public_owner",
        "mentions": [],
        "create_time": datetime.now(UTC).isoformat(),
        "content": text,
    }


@pytest.mark.parametrize(
    ("patch", "reason"),
    [
        ({"historical_context_only": True}, "historical_context_only"),
        ({"sender_type": "app"}, "bot_message"),
        ({"sender_type": ""}, "human_identity_unverified"),
        ({"sender_id": ""}, "human_identity_unverified"),
    ],
)
def test_context_feedback_preserves_the_typed_non_execution_cause(
    tmp_path, patch, reason
):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("Context-only input must not invoke an executor or reply")

    result = runtime.process_lark_goal_topic_event(
        **_direct_connection(tmp_path),
        event={**_event("om_context_case", "看看这个 PR。"), **patch},
        answer=forbidden,
        reply_runner=forbidden,
        provider_runner=forbidden,
    )
    assert result["status"] == "context_only_captured"
    assert result["reason"] == reason
    assert normalize_lark_topic_event_rejection_reason(result["reason"]) == reason
    assert result["turn_authorized"] is False
    assert result["model_invoked"] is False
    assert result["external_write_performed"] is False


def test_three_direct_requests_keep_distinct_returns_and_replay_once(
    tmp_path, monkeypatch
):
    """Receipt/transport qualification, not live owner adoption or PR merging."""
    options = _direct_connection(tmp_path)
    monkeypatch.setattr(
        runtime, "ensure_lark_event_inbox_received_reaction", lambda **_: {"ok": True}
    )
    texts = ["修复并合并这个 PR。", "这个 PR 也修一下。", "第三个先 review，别合并。"]
    events = [_event(f"om_request_{index}", text) for index, text in enumerate(texts)]
    answers, returns, reply_state = [], {}, {}
    current_source = ""
    transport = _reply_runner(reply_state)

    def answer(route, text):
        answers.append((route["message_id"], text))
        return {
            "response_text": f"已收到：{text} 这是接收确认，尚未完成工作。",
            "effect_receipt": runtime._session_turn_effect(route),
        }

    def reply(args):
        if "+messages-reply" in args or "+messages-send" in args:
            if "--dry-run" not in args:
                returns[current_source] = ""  # Filled from the provider's retained body below.
        result = transport(args)
        if current_source in returns:
            returns[current_source] = reply_state["reply_text"]
        payload = json.loads(result["stdout"].replace("linkmacbot", "LoopX Mew"))
        if ("+messages-reply" in args or "+messages-send" in args) and "--dry-run" not in args:
            original_id = payload["data"]["message_id"]
            returned_id = "om_return_" + current_source
            message = reply_state["messages"].pop(original_id)
            message["message_id"] = returned_id
            reply_state["messages"][returned_id] = message
            payload["data"]["message_id"] = returned_id
        result["stdout"] = json.dumps(payload)
        return result

    for event in events:
        current_source = event["message_id"]
        result = runtime.process_lark_goal_topic_event(
            **options, event=event, answer=answer, reply_runner=reply
        )
        assert result["status"] == "replied_and_acknowledged", json.dumps(result)
    for event in reversed(events):
        result = runtime.process_lark_goal_topic_event(
            **options, event=event, answer=answer, reply_runner=reply
        )
        assert result["status"] == "already_acknowledged"
    assert answers == [(event["message_id"], event["content"]) for event in events]
    assert set(returns) == {event["message_id"] for event in events}
    for event in events:
        assert event["content"] in returns[event["message_id"]]


def _dual_mention_fixture(tmp_path, *, turn_trigger: str):
    kwargs, _, bindings = _manager_fixture(tmp_path)
    steward_binding = binding_for_goal(bindings, "goal-alpha")
    assert steward_binding is not None
    connect_lark_goal_topic(
        **{**kwargs, "connection_id": steward_binding["connection_id"]},
        session_id="manager-session",
        conversation_kind="manager",
        turn_trigger=turn_trigger,
    )
    updated_targets = read_goal_channel_targets(kwargs["target_path"])
    steward_target_ref = str(steward_binding["target_ref"])
    steward_target = dict(updated_targets["targets"][steward_target_ref])
    steward_identity = dict(steward_target["identity"])
    steward_identity["bot_open_id"] = "ou_steward_bot"
    steward_target["identity"] = steward_identity
    updated_targets["targets"][steward_target_ref] = steward_target
    worker_target = {
        **steward_target,
        "identity": {
            "mode": "project_bot",
            "sender_profile": "worker-bot",
            "sender_identity": "bot",
            "bot_app_id": "cli_worker_bot",
            "bot_open_id": "ou_worker_bot",
            "bot_display_name": "Worker Bot",
        },
    }
    updated_targets["targets"]["lark_worker"] = worker_target
    kwargs["target_path"].write_text(json.dumps(updated_targets), encoding="utf-8")

    steward_payload = read_goal_channel_binding(kwargs["binding_path"])
    updated_steward_binding = binding_for_goal(steward_payload, "goal-alpha")
    assert updated_steward_binding is not None
    worker_binding = {
        **updated_steward_binding,
        "goal_id": "goal-beta",
        "connection_id": "conn_worker_beta",
        "target_ref": "lark_worker",
        "agent_id": "agent-alpha",
        "session_id": "worker-session",
        "topic": {"root_message_id": "om_worker_topic_root"},
        "channel": {
            **updated_steward_binding["channel"],
            "pinned_message_id": "om_worker_topic_root",
        },
        "routing": {
            **updated_steward_binding["routing"],
            "conversation_kind": "goal",
            "capture_scope": "addressed_only",
            "ingress_mode": "session_queue",
        },
    }
    worker_binding["routing"].pop("turn_trigger", None)
    worker_binding.pop("connector", None)
    worker_payload = {
        "schema_version": steward_payload["schema_version"],
        "bindings": {
            "goal-beta": {
                "schema_version": "loopx_goal_channel_connection_set_v0",
                "default_connection_id": "conn_worker_beta",
                "connections": {"conn_worker_beta": worker_binding},
            }
        },
    }
    return {
        "target_payload": read_goal_channel_targets(kwargs["target_path"]),
        "steward_bindings": {"goal-alpha": steward_payload},
        "worker_bindings": {"goal-beta": worker_payload},
        "combined_bindings": {
            "goal-alpha": steward_payload,
            "goal-beta": worker_payload,
        },
        "runtime_root": tmp_path / "runtime",
    }


@pytest.mark.parametrize("turn_trigger", ["addressed", "human_messages"])
def test_dual_mention_steward_and_worker_dedups_steward_silently(
    tmp_path, monkeypatch, turn_trigger
):
    fixture = _dual_mention_fixture(tmp_path, turn_trigger=turn_trigger)
    monkeypatch.setattr(
        runtime, "ensure_lark_event_inbox_received_reaction", lambda **_: {"ok": True}
    )

    def forbidden(*_args, **_kwargs):
        raise AssertionError("Dual-@ Steward route must stay silent context-only")

    dual_event = {
        **_event("om_dual_mention", "@Steward @Worker Bot implement this task"),
        "chat_type": "group",
        "chat_mode": "group",
        "mentions": [
            {"id": {"open_id": "ou_steward_bot"}, "name": "LoopX Mew"},
            {"id": {"open_id": "ou_worker_bot"}, "name": "Worker Bot"},
        ],
    }

    # 1. Dual-@ (@steward + @worker): Steward silently captures context without execution/reply
    #    when Worker holds an active executable Goal binding matching this event.
    steward_result = runtime.process_lark_goal_topic_event(
        target_payload=fixture["target_payload"],
        binding_payloads=fixture["combined_bindings"],
        event=dual_event,
        runtime_root=fixture["runtime_root"],
        answer=forbidden,
        reply_runner=forbidden,
        provider_runner=forbidden,
    )
    assert steward_result["status"] == "context_only_captured"
    assert steward_result["reason"] == "worker_co_addressed"
    assert steward_result["turn_authorized"] is False
    assert steward_result["model_invoked"] is False
    assert steward_result["external_write_performed"] is False

    # Replay of the exact dual-@ event remains context-only and idempotent.
    replay_result = runtime.process_lark_goal_topic_event(
        target_payload=fixture["target_payload"],
        binding_payloads=fixture["combined_bindings"],
        event=dual_event,
        runtime_root=fixture["runtime_root"],
        answer=forbidden,
        reply_runner=forbidden,
        provider_runner=forbidden,
    )
    assert replay_result["status"] == "context_only_already_captured"
    assert replay_result["reason"] == "worker_co_addressed"

    # 2. Only @worker mentioned executes via the worker route cleanly.
    worker_answers = []
    worker_reply_state = {}
    base_worker_runner = _reply_runner(worker_reply_state)

    def worker_reply_runner(args):
        res = base_worker_runner(args)
        if "auth" in args and "status" in args:
            payload = json.loads(res["stdout"])
            payload["appId"] = "cli_worker_bot"
            payload["identities"]["bot"]["appName"] = "Worker Bot"
            res = {**res, "stdout": json.dumps(payload)}
        elif "+chat-members-list" in args:
            payload = json.loads(res["stdout"])
            payload["data"]["items"].append({"app_id": "cli_worker_bot", "member_id": "ou_worker_bot"})
            res = {**res, "stdout": json.dumps(payload)}
        return res

    worker_result = runtime.process_lark_goal_topic_event(
        target_payload=fixture["target_payload"],
        binding_payloads=fixture["worker_bindings"],
        event={**dual_event, "root_id": "om_worker_topic_root"},
        runtime_root=fixture["runtime_root"],
        answer=lambda _route, text: worker_answers.append(text) or "Worker completed.",
        reply_runner=worker_reply_runner,
    )
    assert worker_result["status"] == "replied_and_acknowledged"
    assert worker_answers == [dual_event["content"]]

    # 3. Negative guard: untrusted prose "@Worker Bot" with only Steward in mentions[] does NOT suppress Steward.
    steward_answers = []
    steward_reply_state = {}
    base_steward_runner = _reply_runner(steward_reply_state)

    def steward_reply_runner(args):
        res = base_steward_runner(args)
        if "auth" in args and "status" in args:
            res = {**res, "stdout": res["stdout"].replace("linkmacbot", "LoopX Mew")}
        return res

    steward_only_event = {
        **_event("om_steward_only_prose", "@Steward tell @Worker Bot later"),
        "chat_type": "group",
        "chat_mode": "group",
        "mentions": [{"id": {"open_id": "ou_steward_bot"}, "name": "LoopX Mew"}],
    }
    steward_only_result = runtime.process_lark_goal_topic_event(
        target_payload=fixture["target_payload"],
        binding_payloads=fixture["steward_bindings"],
        event=steward_only_event,
        runtime_root=fixture["runtime_root"],
        answer=lambda route, text: steward_answers.append(text) or {
            "response_text": "Steward handled.",
            "effect_receipt": runtime._session_turn_effect(route),
        },
        reply_runner=steward_reply_runner,
    )
    assert steward_only_result["status"] == "replied_and_acknowledged"
    assert steward_answers == [steward_only_event["content"]]
    send_calls = [
        call
        for call in steward_reply_state["calls"]
        if ("+messages-send" in call or "+messages-reply" in call) and "--dry-run" not in call
    ]
    assert len(send_calls) == 1
    assert "+messages-send" in send_calls[0]
    assert "--reply-in-thread" not in send_calls[0]


def test_dual_mention_with_native_private_profile_group_worker_dedups_steward(tmp_path):
    fixture = _dual_mention_fixture(tmp_path, turn_trigger="addressed")
    # Remove lark_worker from target_payload so detection relies on peer_worker_identities (private_profiles).
    steward_target_ref = next(
        k for k in fixture["target_payload"]["targets"] if k != "lark_worker"
    )
    steward_only_targets = {
        **fixture["target_payload"],
        "targets": {steward_target_ref: fixture["target_payload"]["targets"][steward_target_ref]},
    }
    dual_event = {
        **_event("om_native_worker_dual", "@Steward @NativeWorker handle this"),
        "chat_type": "group",
        "mentions": [
            {"id": {"open_id": "ou_steward_bot"}, "name": "LoopX Mew"},
            {"id": {"app_id": "cli_native_worker"}, "name": "NativeWorker"},
        ],
    }

    def forbidden(*_args, **_kwargs):
        raise AssertionError("Dual-@ with native group worker must keep Steward context-only")

    result = runtime.process_lark_goal_topic_event(
        target_payload=steward_only_targets,
        binding_payloads=fixture["steward_bindings"],
        event=dual_event,
        runtime_root=fixture["runtime_root"],
        answer=forbidden,
        reply_runner=forbidden,
        provider_runner=forbidden,
        peer_worker_identities=[
            {
                "sender_profile": "native-worker",
                "bot_app_id": "cli_native_worker",
                "bot_display_name": "NativeWorker",
            }
        ],
    )
    assert result["status"] == "context_only_captured"
    assert result["reason"] == "worker_co_addressed"
    assert result["turn_authorized"] is False
    assert result["model_invoked"] is False


def _steward_poll_runner():
    state = {}
    base = _reply_runner(state)

    def runner(args):
        res = base(args)
        if "auth" in args and "status" in args:
            res = {**res, "stdout": res["stdout"].replace("linkmacbot", "LoopX Mew")}
        return res

    return state, runner


def _worker_poll_runner():
    state = {}
    base = _reply_runner(state)

    def runner(args):
        res = base(args)
        if "auth" in args and "status" in args:
            payload = json.loads(res["stdout"])
            payload["appId"] = "cli_worker_bot"
            payload["identities"]["bot"]["appName"] = "Worker Bot"
            res = {**res, "stdout": json.dumps(payload)}
        elif "+chat-members-list" in args:
            payload = json.loads(res["stdout"])
            payload["data"]["items"].append(
                {"app_id": "cli_worker_bot", "member_id": "ou_worker_bot"}
            )
            res = {**res, "stdout": json.dumps(payload)}
        return res

    return state, runner


@pytest.mark.parametrize("case", ["target_only", "binding_disabled", "target_disabled"])
def test_dual_mention_with_non_executable_worker_target_runs_steward(
    tmp_path, monkeypatch, case
):
    fixture = _dual_mention_fixture(tmp_path, turn_trigger="addressed")
    monkeypatch.setattr(
        runtime, "ensure_lark_event_inbox_received_reaction", lambda **_: {"ok": True}
    )
    target_payload = json.loads(json.dumps(fixture["target_payload"]))
    bindings = json.loads(json.dumps(fixture["combined_bindings"]))
    if case == "target_only":
        bindings = json.loads(json.dumps(fixture["steward_bindings"]))
    elif case == "binding_disabled":
        bindings["goal-beta"]["bindings"]["goal-beta"]["connections"]["conn_worker_beta"]["enabled"] = False
    elif case == "target_disabled":
        target_payload["targets"]["lark_worker"]["enabled"] = False

    event = {
        **_event(f"om_non_exec_{case}", "@Steward @Worker Bot handle this"),
        "chat_type": "group",
        "chat_mode": "group",
        "root_id": "om_worker_topic_root",
        "mentions": [
            {"id": {"open_id": "ou_steward_bot"}, "name": "LoopX Mew"},
            {"id": {"open_id": "ou_worker_bot"}, "name": "Worker Bot"},
        ],
    }

    worker_poll = runtime.poll_lark_goal_topic_profile_once(
        profile="worker-bot",
        snapshot={"target_payload": target_payload, "binding_payloads": bindings},
        runtime_root=fixture["runtime_root"],
        answer=lambda *_a: "unreachable",
        consume_runner=lambda _a: {"returncode": 0, "stdout": json.dumps(event), "stderr": ""},
    )
    assert worker_poll["status"] == "inactive"

    steward_answers = []
    _state, runner = _steward_poll_runner()
    direct_res = runtime.process_lark_goal_topic_event(
        target_payload=target_payload,
        binding_payloads=bindings,
        event=event,
        runtime_root=fixture["runtime_root"],
        answer=lambda route, text: steward_answers.append(text) or {
            "response_text": "Steward replied on non-executable worker case.",
            "effect_receipt": runtime._session_turn_effect(route),
        },
        reply_runner=runner,
    )
    assert direct_res["status"] == "replied_and_acknowledged"
    assert steward_answers == [event["content"]]

    poll_event = {**event, "message_id": f"om_poll_{case}", "event_id": f"evt_poll_{case}"}
    poll_answers = []
    _pstate, prunner = _steward_poll_runner()
    steward_poll = runtime.poll_lark_goal_topic_profile_once(
        profile="mew",
        snapshot={"target_payload": target_payload, "binding_payloads": bindings},
        runtime_root=fixture["runtime_root"],
        answer=lambda route, text: poll_answers.append(text) or {
            "response_text": "Steward polled and replied.",
            "effect_receipt": runtime._session_turn_effect(route),
        },
        consume_runner=lambda _a: {"returncode": 0, "stdout": json.dumps(poll_event), "stderr": ""},
        reply_runner=prunner,
    )
    assert steward_poll["replied_count"] == 1
    assert steward_poll["event_statuses"] == ["replied_and_acknowledged"]
    assert poll_answers == [poll_event["content"]]


def test_dual_mention_in_different_topic_from_worker_executes_steward(
    tmp_path, monkeypatch
):
    fixture = _dual_mention_fixture(tmp_path, turn_trigger="addressed")
    monkeypatch.setattr(
        runtime, "ensure_lark_event_inbox_received_reaction", lambda **_: {"ok": True}
    )
    snapshot = {
        "target_payload": fixture["target_payload"],
        "binding_payloads": fixture["combined_bindings"],
    }
    other_topic_event = {
        **_event("om_other_topic_dual", "@Steward @Worker Bot check this topic"),
        "chat_type": "group",
        "chat_mode": "group",
        "root_id": "om_unrelated_topic_root",
        "mentions": [
            {"id": {"open_id": "ou_steward_bot"}, "name": "LoopX Mew"},
            {"id": {"open_id": "ou_worker_bot"}, "name": "Worker Bot"},
        ],
    }

    worker_poll = runtime.poll_lark_goal_topic_profile_once(
        profile="worker-bot",
        snapshot=snapshot,
        runtime_root=fixture["runtime_root"],
        answer=lambda *_a: "unreachable",
        consume_runner=lambda _a: {"returncode": 0, "stdout": json.dumps(other_topic_event), "stderr": ""},
    )
    assert worker_poll["replied_count"] == 0
    assert worker_poll["event_statuses"] == ["ignored"]
    assert worker_poll["event_reasons"] == ["topic_mismatch"]

    answers = []
    _state, runner = _steward_poll_runner()
    steward_poll = runtime.poll_lark_goal_topic_profile_once(
        profile="mew",
        snapshot=snapshot,
        runtime_root=fixture["runtime_root"],
        answer=lambda route, text: answers.append(text) or {
            "response_text": "Steward handled other topic.",
            "effect_receipt": runtime._session_turn_effect(route),
        },
        consume_runner=lambda _a: {"returncode": 0, "stdout": json.dumps(other_topic_event), "stderr": ""},
        reply_runner=runner,
    )
    assert steward_poll["replied_count"] == 1
    assert steward_poll["event_statuses"] == ["replied_and_acknowledged"]
    assert answers == [other_topic_event["content"]]


@pytest.mark.parametrize("root_id", ["om_worker_topic_root", ""])
def test_dual_mention_poll_once_dedups_steward_when_worker_matches(
    tmp_path, monkeypatch, root_id
):
    fixture = _dual_mention_fixture(tmp_path, turn_trigger="addressed")
    monkeypatch.setattr(
        runtime, "ensure_lark_event_inbox_received_reaction", lambda **_: {"ok": True}
    )
    snapshot = {
        "target_payload": fixture["target_payload"],
        "binding_payloads": fixture["combined_bindings"],
    }
    event = {
        **_event("om_poll_dual_" + (root_id or "top"), "@Steward @Worker Bot ship fix"),
        "chat_type": "group",
        "chat_mode": "group",
        **({"root_id": root_id} if root_id else {}),
        "mentions": [
            {"id": {"open_id": "ou_steward_bot"}, "name": "LoopX Mew"},
            {"id": {"open_id": "ou_worker_bot"}, "name": "Worker Bot"},
        ],
    }

    def forbidden(*_args, **_kwargs):
        raise AssertionError("Dual-@ Steward poll must stay context-only when Worker matches")

    steward_poll = runtime.poll_lark_goal_topic_profile_once(
        profile="mew",
        snapshot=snapshot,
        runtime_root=fixture["runtime_root"],
        answer=forbidden,
        reply_runner=forbidden,
        provider_runner=forbidden,
        consume_runner=lambda _a: {"returncode": 0, "stdout": json.dumps(event), "stderr": ""},
    )
    assert steward_poll["replied_count"] == 0
    assert steward_poll["event_statuses"] == ["context_only_captured"]
    assert steward_poll["event_reasons"] == ["worker_co_addressed"]

    worker_answers = []
    _wstate, wrunner = _worker_poll_runner()
    worker_poll = runtime.poll_lark_goal_topic_profile_once(
        profile="worker-bot",
        snapshot=snapshot,
        runtime_root=fixture["runtime_root"],
        answer=lambda _route, text: worker_answers.append(text) or "Worker done.",
        consume_runner=lambda _a: {"returncode": 0, "stdout": json.dumps(event), "stderr": ""},
        reply_runner=wrunner,
    )
    assert worker_poll["replied_count"] == 1
    assert worker_poll["event_statuses"] == ["replied_and_acknowledged"]
    assert worker_answers == [event["content"]]


def test_dual_mention_top_level_ambiguous_multi_topic_worker_executes_steward(
    tmp_path, monkeypatch
):
    fixture = _dual_mention_fixture(tmp_path, turn_trigger="addressed")
    monkeypatch.setattr(
        runtime, "ensure_lark_event_inbox_received_reaction", lambda **_: {"ok": True}
    )
    bindings = json.loads(json.dumps(fixture["combined_bindings"]))
    worker_conn = bindings["goal-beta"]["bindings"]["goal-beta"]["connections"]["conn_worker_beta"]
    second_conn = json.loads(json.dumps(worker_conn))
    second_conn["connection_id"] = "conn_worker_gamma"
    second_conn["goal_id"] = "goal-gamma"
    second_conn["channel"]["pinned_message_id"] = "om_worker_topic_root_2"
    second_conn["topic"]["root_message_id"] = "om_worker_topic_root_2"
    bindings["goal-gamma"] = {
        "schema_version": bindings["goal-beta"]["schema_version"],
        "bindings": {
            "goal-gamma": {
                "schema_version": "loopx_goal_channel_connection_set_v0",
                "default_connection_id": "conn_worker_gamma",
                "connections": {"conn_worker_gamma": second_conn},
            }
        },
    }
    snapshot = {"target_payload": fixture["target_payload"], "binding_payloads": bindings}
    top_event = {
        **_event("om_ambig_top_dual", "@Steward @Worker Bot clarify route"),
        "chat_type": "group",
        "chat_mode": "group",
        "mentions": [
            {"id": {"open_id": "ou_steward_bot"}, "name": "LoopX Mew"},
            {"id": {"open_id": "ou_worker_bot"}, "name": "Worker Bot"},
        ],
    }

    worker_poll = runtime.poll_lark_goal_topic_profile_once(
        profile="worker-bot",
        snapshot=snapshot,
        runtime_root=fixture["runtime_root"],
        answer=lambda *_a: "unreachable",
        consume_runner=lambda _a: {"returncode": 0, "stdout": json.dumps(top_event), "stderr": ""},
    )
    assert worker_poll["replied_count"] == 0
    assert worker_poll["event_statuses"] == ["topic_context_ambiguous"]

    answers = []
    _state, runner = _steward_poll_runner()
    steward_poll = runtime.poll_lark_goal_topic_profile_once(
        profile="mew",
        snapshot=snapshot,
        runtime_root=fixture["runtime_root"],
        answer=lambda route, text: answers.append(text) or {
            "response_text": "Steward handled ambiguous top-level dual-@.",
            "effect_receipt": runtime._session_turn_effect(route),
        },
        consume_runner=lambda _a: {"returncode": 0, "stdout": json.dumps(top_event), "stderr": ""},
        reply_runner=runner,
    )
    assert steward_poll["replied_count"] == 1
    assert steward_poll["event_statuses"] == ["replied_and_acknowledged"]
    assert answers == [top_event["content"]]


def test_dual_mention_with_native_group_worker_respects_granted_groups(
    ordinary, tmp_path, monkeypatch  # noqa: F811
):
    from loopx.extensions.lark.conversation_identity import identity_ref
    from test_lark_private_conversations import connect_group

    monkeypatch.setattr(
        runtime, "ensure_lark_event_inbox_received_reaction", lambda **_: {"ok": True}
    )
    _store, priv_runtime, provider, transport = connect_group(ordinary)
    with closing(priv_runtime):
        profiles = transport.profiles()
        native_cfg = profiles["notes-app"]
        assert len(native_cfg["group_refs"]) == 2
        native_provider_ref = native_cfg["provider_ref"]
        assert set(native_cfg["group_refs"]) == {
            identity_ref(native_provider_ref, "oc_community"),
            identity_ref(native_provider_ref, "oc_second"),
        }

        steward_dir = tmp_path / "steward-g1-g3"
        steward_fixture = _dual_mention_fixture(steward_dir, turn_trigger="addressed")
        steward_targets = {
            k: v for k, v in steward_fixture["target_payload"]["targets"].items() if k != "lark_worker"
        }
        g1_target_ref, g1_target = next(iter(steward_targets.items()))
        targets = {
            **steward_fixture["target_payload"],
            "targets": {
                g1_target_ref: g1_target,
                "lark_g3": {
                    **g1_target,
                    "channel": {**g1_target["channel"], "chat_id": "oc_third"},
                },
            },
        }
        g1_chat_id = g1_target["channel"]["chat_id"]
        # Grant native worker [g1_chat_id, oc_second]; oc_third remains Steward-only.
        binding_row = transport.bindings.read()["bindings"][0]
        refs = [identity_ref(native_provider_ref, chat) for chat in (g1_chat_id, "oc_second")]
        transport.bindings.configure(
            transport_ref="notes-app",
            project_ref=binding_row["project_ref"],
            executor_endpoint_id="codex",
            audience="group",
            group_refs=refs,
            available_group_refs=refs,
        )
        profiles = transport.profiles()

        g1_bindings = steward_fixture["steward_bindings"]["goal-alpha"]
        g1_conn_id, g1_conn = next(
            iter(g1_bindings["bindings"]["goal-alpha"]["connections"].items())
        )
        g3_conn = {
            **g1_conn,
            "connection_id": "conn_manager_g3",
            "target_ref": "lark_g3",
        }
        binding_payloads = {
            "goal-alpha": {
                **g1_bindings,
                "bindings": {
                    "goal-alpha": {
                        **g1_bindings["bindings"]["goal-alpha"],
                        "connections": {
                            g1_conn_id: g1_conn,
                            "conn_manager_g3": g3_conn,
                        },
                    }
                },
            }
        }
        snapshot = {
            "target_payload": targets,
            "binding_payloads": binding_payloads,
            "private_profiles": profiles,
        }

        def make_dual_event(name: str, chat_id: str) -> dict[str, object]:
            mentions = [
                {"id": {"open_id": "ou_steward_bot"}, "name": "LoopX Mew"},
                {"id": {"app_id": native_cfg["bot_app_id"], "open_id": "ou_notes_app_bot"}, "name": "Notes App"},
            ]
            ev = provider.topic(name, "@LoopX Mew @Notes App handle this", chat=chat_id, sender="ou_public_owner")
            ev["chat_mode"] = "group"
            ev["mentions"] = mentions
            provider.messages[ev["message_id"]]["mentions"] = mentions
            return ev

        # Case 1: Dual-@ in G3 (oc_third) where native worker is NOT granted -> worker rejects, Steward replies once.
        g3_event = make_dual_event("dual_g3", "oc_third")
        worker_g3 = runtime.poll_lark_goal_topic_profile_once(
            profile="notes-app",
            snapshot=snapshot,
            runtime_root=transport.runtime_root,
            answer=lambda *_a: pytest.fail("ungranted native worker must not answer"),
            consume_runner=lambda _a: {"returncode": 0, "stdout": json.dumps(g3_event), "stderr": ""},
            private_admitter=transport.admit,
        )
        assert worker_g3["event_statuses"] == ["audience_rejected"]

        steward_answers = []
        _sstate, srunner = _steward_poll_runner()
        def g3_reply_runner(args):
            if "chats" in args:
                return {"returncode": 0, "stdout": json.dumps({"data": {"chat_id": "oc_third"}})}
            if "+messages-send" in args:
                content = args[args.index("--content") + 1]
                if "--dry-run" in args:
                    return {"returncode": 0, "stdout": json.dumps({"api": [{"body": {"msg_type": "post", "content": content}}]})}
                _sstate.setdefault("calls", []).append(args)
                _sstate["last_content"] = content
                return {"returncode": 0, "stdout": json.dumps({"data": {"message_id": "om_g3_reply"}})}
            if "+messages-mget" in args:
                return {"returncode": 0, "stdout": json.dumps({"data": {"items": [{
                    "message_id": "om_g3_reply", "msg_type": "post", "chat_id": "oc_third",
                    "body": {"content": _sstate["last_content"]},
                    "sender": {"id": "cli_steward", "sender_type": "app"},
                }]}})}
            return srunner(args)

        steward_g3 = runtime.poll_lark_goal_topic_profile_once(
            profile="mew",
            snapshot=snapshot,
            runtime_root=steward_dir / "runtime",
            answer=lambda route, text: steward_answers.append(text) or {
                "response_text": "Steward replied in G3.",
                "effect_receipt": runtime._session_turn_effect(route),
            },
            consume_runner=lambda _a: {"returncode": 0, "stdout": json.dumps(g3_event), "stderr": ""},
            reply_runner=g3_reply_runner,
        )
        assert steward_g3["replied_count"] == 1, steward_g3
        assert steward_g3["event_statuses"] == ["replied_and_acknowledged"]
        assert steward_answers == [g3_event["content"]]

        # Case 2: Dual-@ in G1 (granted to native worker) -> native worker admits, Steward stays context-only silent.
        g1_event = make_dual_event("dual_g1", g1_chat_id)
        worker_g1 = runtime.poll_lark_goal_topic_profile_once(
            profile="notes-app",
            snapshot=snapshot,
            runtime_root=transport.runtime_root,
            answer=lambda *_a: pytest.fail("native path owns admission"),
            consume_runner=lambda _a: {"returncode": 0, "stdout": json.dumps(g1_event), "stderr": ""},
            private_admitter=transport.admit,
        )
        assert worker_g1["event_statuses"] == ["durably_accepted"]

        steward_g1 = runtime.poll_lark_goal_topic_profile_once(
            profile="mew",
            snapshot=snapshot,
            runtime_root=steward_dir / "runtime",
            answer=lambda *_a: pytest.fail("Steward must stay silent when granted native worker handles dual-@"),
            consume_runner=lambda _a: {"returncode": 0, "stdout": json.dumps(g1_event), "stderr": ""},
            reply_runner=srunner,
        )
        assert steward_g1["replied_count"] == 0
        assert steward_g1["event_statuses"] == ["context_only_captured"]
        assert steward_g1["event_reasons"] == ["worker_co_addressed"]
